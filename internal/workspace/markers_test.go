package workspace

import (
	"context"
	"fmt"
	"path/filepath"
	"slices"
	"testing"

	"github.com/rutts29/fleet/internal/gitx"
)

func TestAddedMarkers(t *testing.T) {
	for name, c := range map[string]struct {
		diff string
		want [][2]int
	}{
		"a complete block added":   {"@@ -0,0 +3,5 @@\n+<<<<<<< HEAD\n+mine\n+=======\n+theirs\n+>>>>>>> abc (x)\n", [][2]int{{3, 7}}},
		"diff3 block":              {"@@ -1 +1,7 @@\n-x\n+<<<<<<< ours\n+a\n+||||||| base\n+o\n+=======\n+b\n+>>>>>>> theirs\n", [][2]int{{1, 7}}},
		"CRLF and bare markers":    {"@@ -0,0 +1,3 @@\n+<<<<<<<\r\n+=======\r\n+>>>>>>>\r\n", [][2]int{{1, 3}}},
		"lone heading underline":   {"@@ -0,0 +1,2 @@\n+Title\n+=======\n", nil},
		"start and end, no =====":  {"@@ -0,0 +1,2 @@\n+<<<<<<< HEAD\n+>>>>>>> x\n", nil},
		"lines the file had":       {"@@ -2 +2 @@\n-old\n+new\n", nil},
		"removed block":            {"@@ -1,3 +0,0 @@\n-<<<<<<< a\n-=======\n->>>>>>> b\n", nil},
		"marker-ish text":          {"@@ -0,0 +1,3 @@\n+<<<<<<<< eight\n+ =======\n+>>>>>>>> eight\n", nil},
		"split over two hunks":     {"@@ -1 +1 @@\n-a\n+<<<<<<< HEAD\n@@ -3 +3,3 @@\n-c\n+x\n+=======\n+>>>>>>> t\n", [][2]int{{1, 5}}},
		"a +++ line inside a hunk": {"@@ -0,0 +1,4 @@\n++++ not a header\n+<<<<<<< a\n+=======\n+>>>>>>> b\n", [][2]int{{2, 4}}},
	} {
		if got := AddedMarkers(c.diff); !slices.Equal(got, c.want) {
			t.Errorf("%s: %v, want %v", name, got, c.want)
		}
	}
}

// FindMarkers on commits: added blocks count, a block the base already had does not, a
// renamed file is compared with its old self, and binary attributes hide nothing.
func TestFindMarkers(t *testing.T) {
	ctx := context.Background()
	r := newRepo(t)
	block := "<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> x\n"
	write(t, filepath.Join(r.dir, "docs", "git.md"), "How a conflict looks:\n"+block)
	git(t, r.dir, "add", ".")
	git(t, r.dir, "commit", "--quiet", "-m", "doc with a block")
	base := git(t, r.dir, "rev-parse", "HEAD")
	git(t, r.dir, "mv", "docs/git.md", "docs/conflicts.md")
	write(t, filepath.Join(r.dir, ".gitattributes"), "*.cfg -diff\n")
	write(t, filepath.Join(r.dir, "x.cfg"), "a\n"+block)
	write(t, filepath.Join(r.dir, "README.rst"), "Title\n=======\n")
	write(t, filepath.Join(r.dir, "a.txt"), "one\n"+block+"three\n")
	git(t, r.dir, "add", ".")
	git(t, r.dir, "commit", "--quiet", "-m", "change")
	tip := git(t, r.dir, "rev-parse", "HEAD")
	got, err := FindMarkers(ctx, gitx.Repo{Dir: r.dir}, base, tip, map[string]string{"docs/conflicts.md": "docs/git.md"})
	if err != nil {
		t.Fatal(err)
	}
	if fmt.Sprint(got) != "[a.txt:2-6 x.cfg:2-6]" {
		t.Fatalf("got %v, want a.txt and x.cfg only", got)
	}
	if none, err := FindMarkers(ctx, gitx.Repo{Dir: r.dir}, tip, tip, nil); err != nil || none != nil {
		t.Fatalf("no change, no markers: %v %v", none, err)
	}
}

// The review's sequence: a conflict on two hunks of one file, one resolved, git add -A,
// sync again. Sync must not continue the rebase, and must name the block left.
func TestSyncRefusesToContinueWithMarkersStaged(t *testing.T) {
	ctx := context.Background()
	r := newRepo(t)
	write(t, filepath.Join(r.dir, "guide.md"), "# Guide\n\none\n\ntwo\n\nthree\n\nfour\n")
	git(t, r.dir, "add", ".")
	git(t, r.dir, "commit", "--quiet", "-m", "guide")
	git(t, r.dir, "--git-dir", r.trunk, "fetch", "--quiet", "--no-tags", r.dir, "HEAD:refs/heads/main")
	l := r.local(t)
	info, err := l.Create(ctx, Spec{Name: "w"})
	if err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(info.Path, "guide.md"), "# Guide\n\nONE-B\n\ntwo\n\nthree\n\nFOUR-B\n")
	git(t, info.Path, "commit", "--quiet", "-am", "b (guide)")
	r.advance(t, "guide.md", "# Guide\n\nONE-A\n\ntwo\n\nthree\n\nFOUR-A\n")
	res, err := l.Sync(ctx, "w")
	if err != nil || res.Status != Conflict || len(res.Markers) != 0 {
		t.Fatalf("first sync stops on the conflict: %+v %v", res, err)
	}
	// Resolve only the first hunk, stage everything, sync again.
	half := "# Guide\n\nONE-A ONE-B\n\ntwo\n\nthree\n\n<<<<<<< HEAD\nFOUR-A\n=======\nFOUR-B\n>>>>>>> b (guide)\n"
	write(t, filepath.Join(info.Path, "guide.md"), half)
	git(t, info.Path, "add", "-A")
	res, err = l.Sync(ctx, "w")
	if err != nil || res.Status != Conflict || !slices.Equal(res.Conflicts, []string{"guide.md"}) || !slices.Equal(res.Markers, []string{"guide.md:9-13"}) {
		t.Fatalf("sync must refuse while a block is staged: %+v %v", res, err)
	}
	if !inRebase(ctx, info.Path) {
		t.Fatal("the rebase must be left in progress")
	}
	write(t, filepath.Join(info.Path, "guide.md"), "# Guide\n\nONE-A ONE-B\n\ntwo\n\nthree\n\nFOUR-A FOUR-B\n")
	git(t, info.Path, "add", "-A")
	if res, err = l.Sync(ctx, "w"); err != nil || res.Status != Rebased {
		t.Fatalf("resolved: sync finishes the rebase: %+v %v", res, err)
	}
}

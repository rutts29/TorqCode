package gitx

import (
	"context"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func repo(t *testing.T) Repo {
	t.Helper()
	dir := t.TempDir()
	r := Repo{Dir: dir, Env: []string{"GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "GIT_AUTHOR_NAME=t", "GIT_AUTHOR_EMAIL=t@x", "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL=t@x"}}
	must(t, r, "init", "--quiet", "--initial-branch=main")
	return r
}

func must(t *testing.T, r Repo, args ...string) string {
	t.Helper()
	out, err := r.Run(context.Background(), args...)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func write(t *testing.T, r Repo, path, content string) {
	t.Helper()
	p := filepath.Join(r.Dir, path)
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func commitAll(t *testing.T, r Repo, msg string) string {
	t.Helper()
	must(t, r, "add", "-A")
	must(t, r, "commit", "--quiet", "-m", msg)
	return must(t, r, "rev-parse", "HEAD")
}

const pySource = `import os

X = 1


class Alpha:
    def method(self):
        return 1


def beta():
    return 2


def gamma():
    return 3
`

func TestPythonSymbols(t *testing.T) {
	r := repo(t)
	write(t, r, "m.py", pySource)
	write(t, r, "gone.py", "def old():\n    pass\n")
	write(t, r, "notes.txt", "def not_python():\n")
	base := commitAll(t, r, "base")

	write(t, r, "m.py", `import os

X = 2


class Alpha:
    def method(self):
        return 10


def beta():
    return 2


def gamma():
    return 3


async def delta():
    return 4
`)
	write(t, r, "new.py", "class Fresh:\n    pass\n\n\ndef made():\n    pass\n")
	write(t, r, "notes.txt", "def still_not_python():\n")
	must(t, r, "rm", "--quiet", "gone.py")
	head := commitAll(t, r, "change")

	got, err := r.PythonSymbols(context.Background(), base, head)
	if err != nil {
		t.Fatal(err)
	}
	want := map[string][]string{
		// A method reports its class. Module-level X and untouched beta report
		// nothing. gamma is the known over-report: a hunk that only appends
		// after it takes it as context (documented on PythonSymbols).
		"m.py":    {"Alpha", "delta", "gamma"},
		"new.py":  {"Fresh", "made"},
		"gone.py": {"old"},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
}

func TestPythonSymbolsContentThatLooksLikeAHeader(t *testing.T) {
	r := repo(t)
	write(t, r, "m.py", "def a():\n    pass\n")
	base := commitAll(t, r, "base")
	// An added line "++ b/evil.py" shows in the diff as "+++ b/evil.py".
	write(t, r, "m.py", "def a():\n    pass\n++ b/evil.py\n-- a/evil2.py\n")
	head := commitAll(t, r, "change")
	got, err := r.PythonSymbols(context.Background(), base, head)
	if err != nil {
		t.Fatal(err)
	}
	if _, bad := got["evil.py"]; bad || len(got) > 1 {
		t.Fatalf("content was parsed as a file header: %v", got)
	}
}

func TestChangesSeesBothSidesOfARename(t *testing.T) {
	r := repo(t)
	body := "line one\nline two\nline three\nline four\nline five\n"
	write(t, r, "a/old name.txt", body)
	write(t, r, "del.txt", "x\n")
	write(t, r, "mod.txt", "x\n")
	base := commitAll(t, r, "base")
	must(t, r, "mv", "a/old name.txt", "b.txt")
	must(t, r, "rm", "--quiet", "del.txt")
	write(t, r, "mod.txt", "y\n")
	write(t, r, "add.txt", "z\n")
	head := commitAll(t, r, "change")
	got, err := r.Changes(context.Background(), base, head)
	if err != nil {
		t.Fatal(err)
	}
	want := []Change{{Status: "A", Path: "add.txt"}, {Status: "R", OldPath: "a/old name.txt", Path: "b.txt"}, {Status: "D", Path: "del.txt"}, {Status: "M", Path: "mod.txt"}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %+v, want %+v", got, want)
	}
}

func TestMergeTreeReportsConflicts(t *testing.T) {
	r := repo(t)
	write(t, r, "f.txt", "a\n")
	write(t, r, "g.txt", "a\n")
	base := commitAll(t, r, "base")
	write(t, r, "f.txt", "ours\n")
	write(t, r, "g.txt", "ours\n")
	ours := commitAll(t, r, "ours")
	must(t, r, "checkout", "--quiet", base)
	write(t, r, "f.txt", "theirs\n")
	write(t, r, "g.txt", "theirs\n")
	theirs := commitAll(t, r, "theirs")
	_, conflicts, err := r.MergeTree(context.Background(), base, ours, theirs)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(conflicts, []string{"f.txt", "g.txt"}) {
		t.Fatalf("got %v", conflicts)
	}
}

// Review A, F7: a gitlink added, a pointer moved under a .gitmodules that says
// ignore = all, and a gitlink removed are all seen; an ordinary change is not.
func TestSubmodulesSeesGitlinksAndGitmodules(t *testing.T) {
	r := repo(t)
	ctx := context.Background()
	write(t, r, "a.py", "x = 1\n")
	c0 := commitAll(t, r, "seed")
	write(t, r, ".gitmodules", "[submodule \"lib\"]\n\tpath = vendor/lib\n\turl = https://example.invalid/never-verified.git\n\tignore = all\n")
	commit := func(msg string) string { // not commitAll: add -A drops a gitlink that has no directory
		must(t, r, "commit", "--quiet", "-m", msg)
		return must(t, r, "rev-parse", "HEAD")
	}
	must(t, r, "add", ".gitmodules")
	must(t, r, "update-index", "--add", "--cacheinfo", "160000,1111111111111111111111111111111111111111,vendor/lib")
	c1 := commit("add a submodule")
	must(t, r, "update-index", "--cacheinfo", "160000,2222222222222222222222222222222222222222,vendor/lib")
	c2 := commit("move the pointer")
	must(t, r, "update-index", "--force-remove", "vendor/lib")
	c3 := commit("drop it")
	for _, tc := range []struct {
		from, to string
		want     []string
	}{
		{c0, c1, []string{".gitmodules", "vendor/lib"}},
		{c1, c2, []string{"vendor/lib"}},
		{c2, c3, []string{"vendor/lib"}},
	} {
		got, err := r.Submodules(ctx, tc.from, tc.to)
		if err != nil || !reflect.DeepEqual(got, tc.want) {
			t.Fatalf("Submodules(%s..%s) = %v, %v; want %v", tc.from[:7], tc.to[:7], got, err, tc.want)
		}
	}
	write(t, r, "a.py", "x = 3\n")
	c4 := commitAll(t, r, "ordinary")
	if got, err := r.Submodules(ctx, c3, c4); err != nil || got != nil {
		t.Fatalf("an ordinary change: %v, %v", got, err)
	}
}

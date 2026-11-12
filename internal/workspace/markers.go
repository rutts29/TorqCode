package workspace

import (
	"context"
	"errors"
	"fmt"
	"os/exec"
	"regexp"
	"strconv"
	"strings"

	"github.com/rutts29/fleet/internal/gitx"
)

// Markers is an unresolved merge conflict a change adds to one file: each block's first
// and last line in the file as the change leaves it.
type Markers struct {
	Path   string   `json:"path"`
	Blocks [][2]int `json:"blocks"`
}

// String is "path:12-18,40-44".
func (m Markers) String() string {
	var b []string
	for _, r := range m.Blocks {
		b = append(b, fmt.Sprintf("%d-%d", r[0], r[1]))
	}
	return m.Path + ":" + strings.Join(b, ",")
}

// MarkerRule is the rule, as agents and people are told it.
const MarkerRule = "a block of lines the change adds, in one file, in this order: one starting with <<<<<<< , one that is exactly =======, one starting with >>>>>>> (a ||||||| line may come between the first two). A line the file already had never counts, and neither does a lone ======= (a heading underline)"

// FindMarkers returns the conflict-marker blocks that the change from base to tip adds
// (MarkerRule), file by file. tip "" is the index, as a rebase stopped on a conflict has
// it staged. renamed maps a file to the path it was renamed from, so a renamed file is
// compared with its old self. Only files whose new version has a line starting with
// <<<<<<< are diffed; diffs are forced to text, with no external or textconv driver,
// so neither a binary attribute nor the checkout's config can hide a file.
func FindMarkers(ctx context.Context, r gitx.Repo, base, tip string, renamed map[string]string) ([]Markers, error) {
	args := []string{"grep", "-z", "-l", "-a"}
	if tip == "" {
		args = append(args, "--cached")
	}
	args = append(args, "-E", "^<<<<<<<( |$)")
	if tip != "" {
		args = append(args, tip)
	}
	out, err := r.Run(ctx, args...)
	var ee *exec.ExitError
	if errors.As(err, &ee) && ee.ExitCode() == 1 && out == "" { // nothing matched
		return nil, nil
	} else if err != nil {
		return nil, err
	}
	var found []Markers
	for p := range strings.SplitSeq(strings.Trim(out, "\x00"), "\x00") {
		p = strings.TrimPrefix(p, tip+":")
		args := []string{"diff", "-U0", "--text", "--no-ext-diff", "--no-textconv", "--no-color", "-M"}
		if tip == "" {
			args = append(args, "--cached", base)
		} else {
			args = append(args, base, tip)
		}
		args = append(args, "--", p)
		if old := renamed[p]; old != "" {
			args = append(args, old)
		}
		diff, err := r.Run(ctx, args...)
		if err != nil {
			return nil, err
		}
		if blocks := AddedMarkers(diff); len(blocks) > 0 {
			found = append(found, Markers{Path: p, Blocks: blocks})
		}
	}
	return found, nil
}

var hunk = regexp.MustCompile(`^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@`)

// AddedMarkers reads a -U0 diff of one file and returns the complete marker blocks
// (MarkerRule) among its added lines, by line number in the new file. Hunk lengths are
// counted from each header, so an added line that begins "++" is never taken for one.
func AddedMarkers(diff string) [][2]int {
	var blocks [][2]int
	start, sep := 0, false
	lines := strings.Split(diff, "\n")
	for i := 0; i < len(lines); i++ {
		m := hunk.FindStringSubmatch(lines[i])
		if m == nil {
			continue
		}
		del, add, at := count(m[1]), count(m[3]), atoi(m[2])
		for i++; i < len(lines) && (del > 0 || add > 0); i++ {
			l := lines[i]
			switch {
			case strings.HasPrefix(l, "-"):
				del--
				continue
			case strings.HasPrefix(l, "\\"): // "\ No newline at end of file"
				continue
			case !strings.HasPrefix(l, "+"): // a short hunk: leave this line to the outer loop
				del, add = 0, 0
				i--
				continue
			}
			add--
			line := strings.TrimSuffix(l[1:], "\r")
			switch {
			case isMarker(line, "<<<<<<<"):
				start, sep = at, false
			case start > 0 && !sep && isMarker(line, "|||||||"):
			case start > 0 && line == "=======":
				sep = true
			case start > 0 && sep && isMarker(line, ">>>>>>>"):
				blocks = append(blocks, [2]int{start, at})
				start, sep = 0, false
			}
			at++
		}
		i--
	}
	return blocks
}

// isMarker: the marker alone, or followed by a space and a label, as git writes it.
func isMarker(line, m string) bool { return line == m || strings.HasPrefix(line, m+" ") }

func count(s string) int {
	if s == "" {
		return 1
	}
	return atoi(s)
}

func atoi(s string) int {
	n, _ := strconv.Atoi(s)
	return n
}

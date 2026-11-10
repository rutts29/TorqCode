package verify

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

// A carried test (storeBaseline) stays required until a change makes it pass again.
// A human who changed trunk on purpose (a skip, an xfail, a test known broken for
// now) accepts it instead: `fleet baseline accept`. The acceptance lives in the
// stored baseline of trunk itself. Each accepted test gets its real outcome back
// (or leaves the outcomes when it did not report) and leaves "carried"; nothing
// else in the file changes. Every later baseline is compared with that file or a
// newer one (previousBaseline takes the newest stored baseline of a first-parent
// ancestor), where the test does not pass, so it is never carried again; if it
// passes again later, it is an ordinary passing test from then on.

// CarriedTest is one test trunk's baseline keeps as required although it does not
// pass on trunk: what really happened, since which trunk commit.
type CarriedTest struct {
	Test    string `json:"test"`
	Outcome string `json:"outcome"`
	Since   string `json:"since"`
}

// ErrNoBaseline: trunk has no stored baseline yet. The next verification makes one.
var ErrNoBaseline = errors.New("no stored baseline for this trunk commit yet: the next verification makes one")

// ErrNotCarried: an accepted test is not one the baseline carries.
var ErrNotCarried = errors.New("not carried by trunk's baseline")

// Carried lists the tests the stored baseline of sha carries, sorted.
func (r *Runner) Carried(sha string) ([]CarriedTest, error) {
	r.store.Lock()
	defer r.store.Unlock()
	_, doc, err := r.readBaseline(sha)
	if err != nil {
		return nil, err
	}
	return carriedList(doc.Carried, nil), nil
}

// Accept stops requiring tests (all of the carried ones with all) in trunk's stored
// baseline. trunk is read under the baseline lock, so no baseline is stored between
// that read and the rewrite. record puts the decision in the log before the file
// changes: a crash between the two leaves the tests required, and the human accepts
// again. Every test must be carried, or nothing happens.
func (r *Runner) Accept(ctx context.Context, trunk func() string, tests []string, all bool, record func(sha string, tests []string) error) (string, []CarriedTest, error) {
	r.store.Lock()
	defer r.store.Unlock()
	sha := trunk()
	raw, doc, err := r.readBaseline(sha)
	if err != nil {
		return sha, nil, err
	}
	if all {
		tests = slices.Collect(maps.Keys(doc.Carried))
		if len(tests) == 0 {
			return sha, nil, fmt.Errorf("%w: the baseline of %s carries no test", ErrNotCarried, sha)
		}
	}
	tests = slices.Compact(slices.Sorted(slices.Values(tests)))
	var missing []string
	for _, id := range tests {
		if _, ok := doc.Carried[id]; !ok {
			missing = append(missing, id)
		}
	}
	if len(missing) > 0 {
		return sha, nil, fmt.Errorf("%w (%s): %s", ErrNotCarried, sha, strings.Join(missing, ", "))
	}
	accepted := carriedList(doc.Carried, tests)
	out, err := acceptIn(raw, doc, tests)
	if err != nil {
		return sha, nil, err
	}
	if err := record(sha, tests); err != nil {
		return sha, nil, err
	}
	if err := writeAtomic(filepath.Join(r.baselineDir(), sha+".json"), out); err != nil {
		return sha, nil, fmt.Errorf("the acceptance is in the log but the baseline of %s was not rewritten (the tests stay required; accept again): %w", sha, err)
	}
	r.log.Warn("baseline: tests accepted as no longer passing, no longer required", "sha", sha, "tests", tests)
	return sha, accepted, nil
}

func (r *Runner) readBaseline(sha string) ([]byte, baselineDoc, error) {
	var doc baselineDoc
	raw, err := os.ReadFile(filepath.Join(r.baselineDir(), sha+".json"))
	if errors.Is(err, fs.ErrNotExist) {
		return nil, doc, fmt.Errorf("%w (%s)", ErrNoBaseline, sha)
	}
	if err == nil {
		err = json.Unmarshal(raw, &doc)
	}
	return raw, doc, err
}

// acceptIn rewrites a stored baseline without the accepted tests' requirement: each
// gets its real outcome back (none when it did not report) and leaves "carried",
// which goes when it empties. Every other top-level field keeps its bytes.
func acceptIn(raw []byte, doc baselineDoc, tests []string) ([]byte, error) {
	var m map[string]json.RawMessage
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, err
	}
	for _, id := range tests {
		if o := doc.Carried[id].Outcome; o == "missing" {
			delete(doc.Outcomes, id)
		} else {
			doc.Outcomes[id] = o
		}
		delete(doc.Carried, id)
	}
	var err error
	if m["outcomes"], err = json.Marshal(doc.Outcomes); err != nil {
		return nil, err
	}
	delete(m, "carried")
	if len(doc.Carried) > 0 {
		if m["carried"], err = json.Marshal(doc.Carried); err != nil {
			return nil, err
		}
	}
	return json.Marshal(m)
}

// carriedList is the carried tests as a sorted list, only those named when only is set.
func carriedList(c map[string]carriedRun, only []string) []CarriedTest {
	out := []CarriedTest{}
	for id, run := range c {
		if only == nil || slices.Contains(only, id) {
			out = append(out, CarriedTest{Test: id, Outcome: run.Outcome, Since: run.Since})
		}
	}
	slices.SortFunc(out, func(a, b CarriedTest) int { return strings.Compare(a.Test, b.Test) })
	return out
}

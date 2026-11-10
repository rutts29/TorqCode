package queue

import (
	"encoding/json"
	"fmt"
	"slices"
	"testing"
)

// Review adversarial-0.1.0 L8: a digest entry is bounded where it is built. A list inside
// the bounds is the list it was given (so every real landing, and every logged one,
// is as before); a larger one keeps the first files and symbols and counts the rest.
func TestCapFiles(t *testing.T) {
	small := []FileChange{{Path: "a.py", Status: "modify", Symbols: []string{"f", "g"}}, {Path: "b.md", Status: "add"}}
	if got, omitted := capFiles(small); omitted != 0 || &got[0] != &small[0] {
		t.Fatalf("a small list was rebuilt: %+v %d", got, omitted)
	}
	if got, omitted := capFiles(nil); got != nil || omitted != 0 {
		t.Fatalf("nil: %#v %d", got, omitted)
	}
	var big []FileChange
	for i := range MaxDigestFiles + 7 {
		f := FileChange{Path: fmt.Sprintf("gen/m%03d.py", i), Status: "add"}
		for k := range MaxDigestSymbols + 3 {
			f.Symbols = append(f.Symbols, fmt.Sprintf("s%d", k))
		}
		big = append(big, f)
	}
	got, omitted := capFiles(big)
	if len(got) != MaxDigestFiles || omitted != 7 || got[0].Path != "gen/m000.py" {
		t.Fatalf("%d files, %d omitted", len(got), omitted)
	}
	for _, f := range got {
		if len(f.Symbols) != MaxDigestSymbols || f.SymbolsOmitted != 3 || f.Symbols[0] != "s0" {
			t.Fatalf("%s: %d symbols, %d omitted", f.Path, len(f.Symbols), f.SymbolsOmitted)
		}
	}
	if len(big[0].Symbols) != MaxDigestSymbols+3 {
		t.Fatal("capFiles changed its input")
	}
	// One file with too many symbols is cut alone; the count fields are new and omitted when zero.
	one := slices.Clone(small)
	one[0].Symbols = big[0].Symbols
	got, omitted = capFiles(one)
	if omitted != 0 || len(got) != 2 || got[0].SymbolsOmitted != 3 || got[1].SymbolsOmitted != 0 {
		t.Fatalf("%+v %d", got, omitted)
	}
	b, _ := json.Marshal(Digest{Files: small})
	if want := `{"job":"","sha":"","agent":"","files":[{"path":"a.py","status":"modify","symbols":["f","g"]},{"path":"b.md","status":"add"}],"goal":{"agent_written":false,"text":""}}`; string(b) != want {
		t.Fatalf("an uncapped digest's JSON changed:\n%s\n%s", b, want)
	}
}

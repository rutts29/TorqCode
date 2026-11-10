package main

import (
	"bytes"
	"errors"
	"strings"
	"testing"
)

// Surface review F1a: an agent-written string cannot rewrite a person's terminal. The
// printer escapes every string with a control or format character, whatever the verb,
// and leaves plain strings and fleet's own (trusted) text as they are.
func TestPrinterEscapesWhatAnAgentWrote(t *testing.T) {
	var b bytes.Buffer
	p := &printer{w: &b}
	goal := "g\x1b[2K\rL9     bob    9      active"
	pattern := "tests/x\nL8     bob    8      active   23:59:59  -  pkg/**"
	p.printf("%s\t%s\t%s\n", "L1", goal, pattern)
	p.printf("goal %q\n", goal)
	p.printf("%v\n", errors.New("bad \x1b]0;title\x07"))
	p.printf("%s\n", []string{"a\u202eb", "plain"})
	p.printf("%s\n", trusted("{\n  \"json\": 1\n}"))
	p.printf("%-6s|\n", "ok")
	out := b.String()
	for _, raw := range []string{"\x1b", "\r", "\x07", "\u202e", "\nL8"} {
		if strings.Contains(out, raw) {
			t.Fatalf("raw %q reached the terminal:\n%s", raw, out)
		}
	}
	for _, want := range []string{
		`L1	"g\x1b[2K\rL9     bob    9      active"	"tests/x\nL8     bob    8      active   23:59:59  -  pkg/**"`,
		`goal "g\x1b[2K\rL9     bob    9      active"` + "\n", // %q quotes once, not twice
		`"bad \x1b]0;title\a"`,
		"[\"a\\u202eb\" plain]",
		"{\n  \"json\": 1\n}\n",
		"ok    |\n",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("missing %q in:\n%s", want, out)
		}
	}
}

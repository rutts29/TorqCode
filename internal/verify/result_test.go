package verify

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestSummaryKeepsFailuresNotFlags(t *testing.T) {
	raw := `{"verdict":"fail",
	 "reasons":[
	  {"code":"pass_to_pass_failed","message":"1 test broke","tests":["tests/b.py::y","tests/a.py::x"]},
	  {"code":"assertion_removed","message":"an assert went","tests":["tests/c.py::z"]}],
	 "evidence":{"pass_to_pass":{"failed":[{"id":"tests/a.py::x","message":"assert 1 == 2"}]},
	  "fail_to_pass":[{"messages":{"tests/b.py::y":"boom\nline2"}}]}}`
	var r result
	if err := json.Unmarshal([]byte(raw), &r); err != nil {
		t.Fatal(err)
	}
	v := r.summary()
	if len(v.Failing) != 2 || v.Failing[0].ID != "tests/a.py::x" || v.Failing[0].Message != "assert 1 == 2" || v.Failing[1].Message != "boom\nline2" {
		t.Fatalf("failing: %+v", v.Failing)
	}
	if !strings.Contains(v.Summary, "assertion_removed") {
		t.Fatalf("the summary must still name the flag: %s", v.Summary)
	}
}

func TestFirstLinesBounds(t *testing.T) {
	got := firstLines(strings.Repeat("line\n", 100))
	if n := strings.Count(got, "\n"); n != maxMessageLines-1 {
		t.Fatalf("%d lines kept", n+1)
	}
	got = firstLines(strings.Repeat("é", maxMessageBytes))
	if len(got) > maxMessageBytes+3 || !strings.HasSuffix(got, "...") {
		t.Fatalf("length %d", len(got))
	}
}

func TestSummaryNamesTheTestsRunningAtATimeout(t *testing.T) {
	raw := `{"verdict":"error","reasons":[{"code":"timeout","message":"tests/x.py::test_y still running at 900 s","tests":["tests/x.py::test_y"]}]}`
	var r result
	if err := json.Unmarshal([]byte(raw), &r); err != nil {
		t.Fatal(err)
	}
	v := r.summary()
	if len(v.Failing) != 1 || v.Failing[0].ID != "tests/x.py::test_y" || v.Summary != "timeout: tests/x.py::test_y still running at 900 s" {
		t.Fatalf("failing %+v summary %q", v.Failing, v.Summary)
	}
}

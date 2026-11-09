package verify

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/queue"
)

func TestCommandVerdicts(t *testing.T) {
	req := Request{Job: "J7", Attempt: 2, Trunk: "a", Candidate: "b"}
	cases := []struct {
		name, script, want string
		wantErr            bool
	}{
		{"pass, env passed", `test "$FLEET_JOB-$FLEET_ATTEMPT-$FLEET_CANDIDATE" = J7-2-b && echo '{"verdict":"pass"}'`, queue.VerdictPass, false},
		{"fail with a code", `echo '{"verdict":"fail","reasons":[{"code":"pass_to_pass_failed","message":"m","tests":["t::x"]}]}'`, "fail", false},
		{"not a result", `echo nope`, "", true},
		{"timeout", `sleep 5; echo '{"verdict":"pass"}'`, "", true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			v, err := Command{Argv: []string{"sh", "-c", c.script}, Timeout: 300 * time.Millisecond}.Verify(context.Background(), req)
			if (err != nil) != c.wantErr {
				t.Fatalf("err = %v, want error %v", err, c.wantErr)
			}
			if v.Verdict != c.want {
				t.Fatalf("verdict = %q, want %q", v.Verdict, c.want)
			}
			if c.want == "fail" && (len(v.Failing) != 1 || !strings.Contains(v.Summary, "pass_to_pass_failed")) {
				t.Fatalf("summary lost the reason: %+v", v)
			}
		})
	}
}

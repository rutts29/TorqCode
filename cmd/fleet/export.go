package main

import (
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
)

// exportResult is what `fleet export` reports, and the payload of the exported event.
type exportResult struct {
	SHA      string `json:"sha"`
	Branch   string `json:"branch"`
	Remote   string `json:"remote"` // credentials stripped
	Pushed   bool   `json:"pushed"` // false: the remote branch already had this SHA
	PRCmd    string `json:"pr_command"`
	Compare  string `json:"compare_url,omitempty"`
	Recorded bool   `json:"recorded"` // fleetd logged it
}

// exportedRequest is the body of POST /v1/exports, fleetd's record of an export.
type exportedRequest struct {
	SHA    string `json:"sha"`
	Branch string `json:"branch"`
	Remote string `json:"remote"`
}

// exportAction is what an export does to the remote branch.
type exportAction string

const (
	exportNoop   exportAction = "noop"   // the branch already has trunk's tip
	exportCreate exportAction = "create" // the branch does not exist
	exportFF     exportAction = "ff"     // the branch is an ancestor of trunk's tip
	exportForce  exportAction = "force"  // the branch has other history; --force moves it
)

// exportFacts is everything the decision depends on, so it can be tested with no git.
type exportFacts struct {
	Branch        string
	DefaultBranch string // the remote's HEAD; "" when it does not say
	TrunkSHA      string
	RemoteSHA     string // "" when the branch does not exist
	Ancestor      bool   // the remote branch is an ancestor of the trunk tip
	Force         bool
	ForceDefault  bool
}

// isDefaultBranch is conservative when the remote does not name its default:
// main and master are treated as default then, since pushing to them is the
// step that stays a human decision.
func isDefaultBranch(branch, detected string) bool {
	if detected != "" {
		return branch == detected
	}
	return branch == "main" || branch == "master"
}

func planExport(f exportFacts) (exportAction, error) {
	if isDefaultBranch(f.Branch, f.DefaultBranch) && !f.ForceDefault {
		return "", fmt.Errorf("%q is the remote's default branch: fleet export never moves it by default. Export to a review branch and open a pull request; pushing to %s is your decision (--force-default %s)", f.Branch, f.Branch, f.Branch)
	}
	switch {
	case f.RemoteSHA == f.TrunkSHA:
		return exportNoop, nil
	case f.RemoteSHA == "":
		return exportCreate, nil
	case f.Ancestor:
		return exportFF, nil
	case !f.Force:
		return "", fmt.Errorf("%s on the remote is at %s, which is not an ancestor of trunk's %s: it has history trunk does not. Pass --force to replace it", f.Branch, short(f.RemoteSHA), short(f.TrunkSHA))
	}
	return exportForce, nil
}

// agentEnv are the variables fleet sets for an agent's session. A human has none of them.
var agentEnv = []string{"FLEET_TOKEN", "FLEET_TOKEN_FILE", "FLEET_WORKSPACE", "FLEET_WORKSPACE_DIR"}

// refuseAgent stops an export from an agent's session or container.
func refuseAgent(getenv func(string) string) error {
	for _, k := range agentEnv {
		if getenv(k) != "" {
			return fmt.Errorf("fleet export is for a human on the host: this looks like an agent's session (%s is set). Getting trunk into the pull-request flow is not an agent's call", k)
		}
	}
	return nil
}

// redact removes credentials from a remote URL so they never reach the terminal or the log.
func redact(remote string) string {
	if u, err := url.Parse(remote); err == nil && u.User != nil && u.Host != "" {
		u.User = nil
		return u.String()
	}
	return remote
}

// pullRequestLinks gives the command, and for GitHub the compare page, that
// opens a pull request from the exported branch. fleet opens nothing itself.
func pullRequestLinks(remote, branch string) (cmd, compare string) {
	cmd = "gh pr create --head " + branch
	r := strings.TrimSuffix(strings.TrimSuffix(redact(remote), "/"), ".git")
	var path string
	if rest, ok := strings.CutPrefix(r, "git@github.com:"); ok {
		path = rest
	} else if rest, ok := strings.CutPrefix(r, "ssh://github.com/"); ok {
		path = rest
	} else if rest, ok := strings.CutPrefix(r, "https://github.com/"); ok {
		path = rest
	}
	if path == "" {
		return cmd, ""
	}
	return cmd, "https://github.com/" + path + "/compare/" + (&url.URL{Path: branch}).EscapedPath() + "?expand=1"
}

// resolveRemote turns --remote (a name or a URL), or the origin of the repo
// `fleet init` ran in, into something git push accepts from trunk.git.
func (c *cli) resolveRemote(top, flagVal string) (string, error) {
	name := flagVal
	if name == "" {
		name = "origin"
	}
	if err := gitx.CheckRemote(name); err != nil {
		return "", err
	}
	if flagVal != "" && (strings.Contains(flagVal, "://") || strings.ContainsAny(flagVal, ":/") || strings.HasPrefix(flagVal, ".")) {
		return flagVal, nil // a URL or a path
	}
	u, err := gitx.Run(c.ctx, top, "remote", "get-url", "--", name)
	if err == nil && u != "" {
		if err := gitx.CheckRemote(u); err != nil { // a repo's config can hold one too
			return "", fmt.Errorf("remote %q: %w", name, err)
		}
	}
	if err != nil || u == "" {
		if flagVal == "" {
			return "", fmt.Errorf("the repository %s has no origin remote: pass --remote <name|url>", top)
		}
		return "", fmt.Errorf("the repository %s has no remote named %q: pass a URL or add the remote", top, flagVal)
	}
	return u, nil
}

func (c *cli) export(args []string) error {
	remoteFlag := c.fs.String("remote", "", "where to push: a remote name or URL (default: origin of the repo fleet init ran in)")
	force := c.fs.Bool("force", false, "move a branch that exists and is not an ancestor of trunk")
	forceDefault := c.fs.Bool("force-default", false, "allow pushing to the remote's default branch (the branch name must equal it)")
	branch, err := c.parse(args, "BRANCH")
	if err != nil {
		return err
	}
	if err := refuseAgent(os.Getenv); err != nil {
		return err
	}
	if err := gitx.CheckBranchName(c.ctx, branch); err != nil {
		return err
	}
	if *remoteFlag != "" { // refused before any git runs (decisions row 25)
		if err := gitx.CheckRemote(*remoteFlag); err != nil {
			return err
		}
	}
	cl, err := c.client() // finds .fleet; nothing is sent until the push is done
	if err != nil {
		return err
	}
	if tok, err := api.HumanToken(c.dir, false); err != nil || tok == "" {
		return fmt.Errorf("no human token in %s: fleet export runs on the host as the human, where fleetd made it on its first start", c.dir)
	}
	top := filepath.Dir(c.dir)
	trunk := gitx.Hermetic(filepath.Join(c.dir, "trunk.git"))
	sha, err := trunk.RefSHA(c.ctx, "refs/heads/main")
	if err != nil || sha == "" {
		return fmt.Errorf("trunk.git has no main to export (%s): run fleet init", filepath.Join(c.dir, "trunk.git"))
	}
	remote, err := c.resolveRemote(top, *remoteFlag)
	if err != nil {
		return err
	}
	// git runs as the human, with the human's own config and credentials: no
	// fleet token is involved, and trunk.git is only the source of the commit.
	git := gitx.Repo{Dir: filepath.Join(c.dir, "trunk.git")}
	facts := exportFacts{Branch: branch, TrunkSHA: sha, Force: *force, ForceDefault: *forceDefault}
	if facts.DefaultBranch, err = git.RemoteDefaultBranch(c.ctx, remote); err != nil {
		return fmt.Errorf("reach the remote %s: %w", redact(remote), err)
	}
	if facts.RemoteSHA, err = git.RemoteBranch(c.ctx, remote, branch); err != nil {
		return fmt.Errorf("read %s on %s: %w", branch, redact(remote), err)
	}
	if facts.RemoteSHA != "" && facts.RemoteSHA != sha {
		if facts.Ancestor, err = trunk.IsAncestor(c.ctx, facts.RemoteSHA, sha); err != nil {
			return err
		}
	}
	action, err := planExport(facts)
	if err != nil {
		return err
	}
	res := exportResult{SHA: sha, Branch: branch, Remote: redact(remote), Pushed: action != exportNoop}
	res.PRCmd, res.Compare = pullRequestLinks(remote, branch)
	if res.Pushed {
		if err := git.PushCommit(c.ctx, remote, sha, branch, action == exportForce, facts.RemoteSHA); err != nil {
			return fmt.Errorf("push to %s: %w", res.Remote, err)
		}
		res.Recorded = c.recordExport(cl, res)
	}
	return c.print(res, func(p *printer) {
		if !res.Pushed {
			p.printf("%s on %s is already at %s: nothing to push\n", branch, res.Remote, short(sha))
		} else {
			p.printf("pushed %s to %s on %s\n", short(sha), branch, res.Remote)
		}
		p.printf("  sha %s\n", sha)
		if res.Compare != "" {
			p.printf("  open the pull request: %s\n", res.Compare)
		}
		p.printf("  or: %s\n", res.PRCmd)
	})
}

// recordExport tells fleetd, which keeps the log, that trunk went out. The push
// has happened by now, so a daemon that is down or too old is a note on stderr, not a failure.
func (c *cli) recordExport(cl *api.Client, res exportResult) bool {
	ctx := c.ctx
	code, err := cl.Call(ctx, "POST", "/v1/exports", engine.NewKey(), exportedRequest{SHA: res.SHA, Branch: res.Branch, Remote: res.Remote}, nil)
	switch {
	case err != nil:
		fmt.Fprintf(os.Stderr, "fleet: note: the export is not in fleetd's log (%v)\n", err)
	case code >= 300:
		fmt.Fprintf(os.Stderr, "fleet: note: the export is not in fleetd's log: this fleetd has no /v1/exports route (HTTP %d)\n", code)
	default:
		return true
	}
	return false
}

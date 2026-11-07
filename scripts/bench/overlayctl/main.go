// overlayctl drives the overlay workspace provider from the command line for the
// proof and the microbenchmark, one process per operation like `fleet workspace`.
// It stands in until the provider is registered in `fleet` itself.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/signal"

	"github.com/rutts29/fleet/internal/workspace"
)

func main() {
	dir := flag.String("dir", ".fleet", "the .fleet directory")
	root := flag.String("root", "", "the overlay root (base, mnt, layer)")
	mech := flag.String("mech", "auto", "auto, fuse or kernel")
	opts := flag.String("fuse-opts", "", "extra fuse-overlayfs options")
	flag.Parse()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	if err := run(ctx, *dir, *root, *mech, *opts, flag.Args()); err != nil {
		fmt.Fprintln(os.Stderr, "overlayctl:", err)
		os.Exit(1)
	}
}

func run(ctx context.Context, dir, root, mech, opts string, args []string) error {
	var m workspace.Mounter
	switch mech {
	case "auto":
	case "fuse":
		m = workspace.FuseOverlayfs{Options: opts}
	case "kernel":
		m = workspace.KernelOverlay{}
	default:
		return fmt.Errorf("unknown mechanism %q", mech)
	}
	o, err := workspace.NewOverlay(dir, root, m)
	if err != nil {
		return err
	}
	if len(args) == 0 {
		return errors.New("usage: overlayctl [flags] prepare|create NAME [AGENT]|destroy NAME|get NAME|list|sync NAME|lower NAME|gc|cleanup|mech|exec NAME ARGV")
	}
	cmd, args := args[0], args[1:]
	need := func(n int) error {
		if len(args) < n {
			return fmt.Errorf("%s: missing argument", cmd)
		}
		return nil
	}
	switch cmd {
	case "mech":
		fmt.Println(o.Name())
	case "prepare":
		sha, err := o.Prepare(ctx)
		if err != nil {
			return err
		}
		fmt.Println(sha)
	case "create":
		if err := need(1); err != nil {
			return err
		}
		s := workspace.Spec{Name: args[0]}
		if len(args) > 1 {
			s.Agent = args[1]
		}
		info, err := o.Create(ctx, s)
		if err != nil {
			return err
		}
		return printJSON(info)
	case "destroy":
		if err := need(1); err != nil {
			return err
		}
		return o.Destroy(ctx, args[0])
	case "get":
		if err := need(1); err != nil {
			return err
		}
		info, err := o.Get(ctx, args[0])
		if err != nil {
			return err
		}
		return printJSON(info)
	case "list":
		infos, err := o.List(ctx)
		if err != nil {
			return err
		}
		return printJSON(infos)
	case "sync":
		if err := need(1); err != nil {
			return err
		}
		res, err := o.Sync(ctx, args[0])
		if err != nil {
			return err
		}
		return printJSON(res)
	case "lower":
		if err := need(1); err != nil {
			return err
		}
		sha, base, err := o.Lower(args[0])
		if err != nil {
			return err
		}
		fmt.Println(sha, base)
	case "gc":
		removed, err := o.GC(ctx)
		if err != nil {
			return err
		}
		return printJSON(removed)
	case "cleanup":
		rep, err := o.Cleanup(ctx)
		if err != nil {
			return err
		}
		return printJSON(rep)
	case "exec":
		if err := need(2); err != nil {
			return err
		}
		res, err := o.Exec(ctx, args[0], workspace.Cmd{Argv: args[1:], Stdin: os.Stdin, Stdout: os.Stdout, Stderr: os.Stderr})
		if err != nil {
			return err
		}
		if res.ExitCode != 0 {
			os.Exit(res.ExitCode)
		}
	default:
		return fmt.Errorf("unknown command %q", cmd)
	}
	return nil
}

func printJSON(v any) error {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}

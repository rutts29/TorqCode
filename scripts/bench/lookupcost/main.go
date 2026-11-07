// lookupcost times what a failed loose-object probe costs: the only counted
// difference between a clone-with-alternates checkout and `git worktree add`.
// Each probe looks up a different object name in a real objects directory.
package main

import (
	"fmt"
	"os"
	"strconv"
	"syscall"
	"time"
)

func main() {
	dir := os.Args[1]
	n, err := strconv.Atoi(os.Args[2])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	start := time.Now()
	failed := 0
	for i := range n {
		p := fmt.Sprintf("%s/%02x/%038x", dir, i%256, i)
		var st syscall.Stat_t
		var err error
		if i%3 == 0 { // the counted mix: about two failed opens for each failed stat
			err = syscall.Stat(p, &st)
		} else {
			var fd int
			if fd, err = syscall.Open(p, syscall.O_RDONLY, 0); err == nil {
				_ = syscall.Close(fd)
			}
		}
		if err != nil {
			failed++
		}
	}
	d := time.Since(start)
	fmt.Printf("%d probes, %d failed, %.2f s, %.2f us each\n", n, failed, d.Seconds(), d.Seconds()*1e6/float64(n))
}

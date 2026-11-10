package api

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/verify"
)

// `fleet baseline` (status, accept): the tests trunk's baseline keeps as required although
// they do not pass on trunk (verify.storeBaseline), and the human's way to stop requiring
// them when trunk changed on purpose. Both are the human's; the decision is the server's.

// Baselines is what the API needs of the verifier's baseline store (verify.Runner).
type Baselines interface {
	Carried(sha string) ([]verify.CarriedTest, error)
	Accept(ctx context.Context, trunk func() string, tests []string, all bool, record func(sha string, tests []string) error) (string, []verify.CarriedTest, error)
}

type (
	// BaselineStatus is GET /v1/baseline: the log's trunk and what its baseline carries.
	BaselineStatus struct {
		Trunk   string               `json:"trunk"`
		Carried []verify.CarriedTest `json:"carried"`
	}
	// BaselineAcceptRequest names the carried tests to stop requiring, or all of them.
	BaselineAcceptRequest struct {
		Tests  []string `json:"tests,omitempty"`
		All    bool     `json:"all,omitempty"`
		Reason string   `json:"reason"`
	}
	// BaselineAccepted is what an accept did: on which trunk, which tests, the event.
	BaselineAccepted struct {
		Trunk    string               `json:"trunk"`
		Accepted []verify.CarriedTest `json:"accepted"`
		EventIDs []int64              `json:"event_ids"`
	}
)

func (s *server) logTrunk() string {
	var t string
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { t = st.Queue.Trunk })
	return t
}

func (s *server) baselineStatus(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) || !s.hasBaselines(w, r) {
		return
	}
	out := BaselineStatus{Trunk: s.logTrunk()}
	var err error
	if out.Carried, err = s.opts.Baselines.Carried(out.Trunk); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, out)
}

// baselineAccept records the human's acceptance in the log, then rewrites trunk's
// baseline (verify.Runner.Accept): from then on candidates do not need those tests.
func (s *server) baselineAccept(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) || !s.hasBaselines(w, r) {
		return
	}
	var req BaselineAcceptRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if req.Reason == "" || req.All == (len(req.Tests) > 0) {
		s.fail(w, r, http.StatusBadRequest, errors.New("an accept needs a reason, and either tests or all"))
		return
	}
	var ids []int64
	record := func(sha string, tests []string) error {
		res, err := s.e.Do(r.Context(), key, lease.RecordBaselineAccept{SHA: sha, Reason: req.Reason, Tests: tests}, 0)
		ids = res.EventIDs
		return err
	}
	sha, acc, err := s.opts.Baselines.Accept(r.Context(), s.logTrunk, req.Tests, req.All, record)
	if err != nil {
		s.fail(w, r, errStatus(err), fmt.Errorf("baseline of %s: %w", sha, err))
		return
	}
	s.reply(w, r, http.StatusOK, BaselineAccepted{Trunk: sha, Accepted: acc, EventIDs: ids})
}

func (s *server) hasBaselines(w http.ResponseWriter, r *http.Request) bool {
	if s.opts.Baselines == nil {
		s.fail(w, r, http.StatusNotImplemented, errors.New("this fleetd keeps no baselines (verifier_command is set)"))
	}
	return s.opts.Baselines != nil
}

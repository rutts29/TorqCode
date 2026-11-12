package console

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/rutts29/fleet/internal/api"
)

// Live reads a running fleetd through its unix socket. It calls only the read routes
// below, each a short View under the engine's lock like any `fleet board`, and never a
// blocking wait. It calls them with the human's token: a human's read renews no lease,
// so an open console never keeps an agent's lease alive.
type Live struct {
	Client *api.Client // made with the human's token
	Repo   string
	Socket string
}

// liveRoutes is every fleetd route the console reads. Nothing else is ever called.
var liveRoutes = []string{"/v1/health", "/v1/status", "/v1/board", "/v1/queue", "/v1/land"}

// callTimeout bounds one call to fleetd: a wedged daemon shows as down, not as a hung page.
const callTimeout = 5 * time.Second

func (l *Live) get(ctx context.Context, path string) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	var raw json.RawMessage
	if _, err := l.Client.Call(ctx, "GET", path, "", nil, &raw); err != nil {
		return nil, err
	}
	return raw, nil
}

// Snapshot reads the five routes. A fleetd that does not answer is a snapshot with
// Up false and the reason, so the page can say so; at is ignored (live is now).
func (l *Live) Snapshot(ctx context.Context, _ int64) (Snapshot, error) {
	s := Snapshot{Mode: "live", Repo: l.Repo, Socket: l.Socket}
	out := []*json.RawMessage{&s.Health, &s.Status, &s.Board, &s.Queue, &s.Land}
	for i, path := range liveRoutes {
		raw, err := l.get(ctx, path)
		if err != nil && errors.Is(ctx.Err(), context.Canceled) {
			return Snapshot{}, ctx.Err() // our caller gave up: says nothing about fleetd
		}
		if err != nil {
			s.Error = fmt.Sprintf("fleetd did not answer %s: %v", path, err)
			if api.IsDown(err) {
				s.Error = "fleetd is not running: nothing answers on " + l.Socket + ". Start it with `fleetd --dir <repo>/.fleet`."
			}
			return Snapshot{Mode: s.Mode, Repo: s.Repo, Socket: s.Socket, Error: s.Error}, nil
		}
		*out[i] = raw
	}
	s.Up = true
	return s, nil
}

// Events pages fleetd's log, as `fleet events --since` does.
func (l *Live) Events(ctx context.Context, since int64, limit int, _ int64) (json.RawMessage, error) {
	return l.get(ctx, fmt.Sprintf("/v1/events?since=%d&limit=%d", since, limit))
}

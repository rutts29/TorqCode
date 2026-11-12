package console

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"
)

// TailCap is how many of the newest events a live console keeps in memory. Every
// tab's timeline and every /api/events request inside that range is answered from
// this one copy; fleetd is read for it at most once per MinInterval.
const TailCap = 4000

// tailPage is how many events one refresh asks fleetd for. A log that grew by more
// in one interval is caught up over the next refreshes, one page each.
const tailPage = 1000

// busyWait is how long a request outside the tail waits its turn for fleetd before
// it is answered 503: the reads are spaced, not queued without end.
const busyWait = 3 * time.Second

var errBusy = errors.New("the console is reading fleetd for another request; try again in a second")

// tail is the console's own copy of the end of fleetd's log. One fleetd read at a
// time (sem), and never two within MinInterval (last), whoever asks: the page polling
// at the tip, another tab, or a script asking from event 0 again and again.
type tail struct {
	get func(ctx context.Context, path string) (json.RawMessage, error)

	sem    chan struct{} // held by the one request that may read fleetd or the copy
	last   time.Time     // when fleetd was last read for events
	filled bool
	from   int64 // the copy holds every event with id > from
	rows   []tailRow
	err    error // the last refresh's error, kept until the next refresh

	refreshed bool // the last read turn went to the copy; the next one goes to an older request
}

type tailRow struct {
	id  int64
	raw json.RawMessage
}

func newTail(get func(context.Context, string) (json.RawMessage, error)) *tail {
	return &tail{get: get, sem: make(chan struct{}, 1)}
}

// serve answers since/limit as fleetd's GET /v1/events would. The slot is held only
// while reading the copy or fleetd, never while waiting for the next read's turn, so
// requests at the tip are answered from the copy while older ones wait. When a request
// older than the copy is waiting, read turns alternate between it and the copy's
// refresh: neither starves the other, and fleetd still sees one read per MinInterval.
func (t *tail) serve(ctx context.Context, since int64, limit int) (json.RawMessage, error) {
	deadline := time.NewTimer(busyWait)
	defer deadline.Stop()
	for {
		select {
		case t.sem <- struct{}{}:
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-deadline.C:
			return nil, errBusy
		}
		covered := t.filled && since >= t.from
		if time.Since(t.last) >= MinInterval {
			t.last = time.Now()
			if !covered && t.filled && t.refreshed {
				t.refreshed = false // this turn is the older request's
				b, err := t.read(fmt.Sprintf("/v1/events?since=%d&limit=%d", since, limit))
				<-t.sem
				if err != nil {
					return nil, err
				}
				return reencode(b), nil
			}
			t.err, t.refreshed = t.refresh(), true
			covered = t.filled && since >= t.from
		}
		if covered {
			out := []json.RawMessage{}
			for _, r := range t.rows {
				if r.id > since && len(out) < limit {
					out = append(out, r.raw)
				}
			}
			<-t.sem
			return json.Marshal(out) // escapes <, > and & as the snapshot does
		}
		if !t.filled && t.err != nil {
			err := t.err
			<-t.sem
			return nil, err
		}
		// Older than the copy: wait for the next read turn, whoever takes it.
		d := MinInterval - time.Since(t.last)
		<-t.sem
		select {
		case <-time.After(max(d, time.Millisecond)):
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-deadline.C:
			return nil, errBusy
		}
	}
}

// read calls fleetd on a context of its own: a page that gives up does not cut a read
// the copy (or the next page) depends on.
func (t *tail) read(path string) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(context.Background(), callTimeout)
	defer cancel()
	return t.get(ctx, path)
}

func (t *tail) page(since int64) ([]tailRow, error) {
	b, err := t.read(fmt.Sprintf("/v1/events?since=%d&limit=%d", since, tailPage))
	if err != nil {
		return nil, err
	}
	var raws []json.RawMessage
	if err := json.Unmarshal(b, &raws); err != nil {
		return nil, fmt.Errorf("fleetd's events: %w", err)
	}
	rows := make([]tailRow, 0, len(raws))
	for _, r := range raws {
		var e struct {
			ID int64 `json:"id"`
		}
		if err := json.Unmarshal(r, &e); err != nil {
			return nil, fmt.Errorf("fleetd's events: %w", err)
		}
		rows = append(rows, tailRow{e.ID, r})
	}
	return rows, nil
}

// refresh brings the copy up to date with one read (two on the first: where the log
// ends, then its newest page).
func (t *tail) refresh() error {
	if !t.filled {
		b, err := t.read("/v1/health")
		if err != nil {
			return err
		}
		var h struct {
			LastEventID int64 `json:"last_event_id"`
		}
		if err := json.Unmarshal(b, &h); err != nil {
			return fmt.Errorf("fleetd's health: %w", err)
		}
		from := max(0, h.LastEventID-tailPage)
		rows, err := t.page(from)
		if err != nil {
			return err
		}
		t.from, t.rows, t.filled = from, rows, true
		return nil
	}
	if len(t.rows) == 0 {
		rows, err := t.page(t.from)
		if err != nil {
			return err
		}
		t.rows = rows
		return nil
	}
	// Ask from the last event held, so the reply proves the log is still the same log.
	lastID := t.rows[len(t.rows)-1].id
	rows, err := t.page(lastID - 1)
	if err != nil {
		return err
	}
	if len(rows) == 0 || rows[0].id != lastID { // a different log on this socket
		t.filled, t.rows, t.from = false, nil, 0
		return nil
	}
	t.rows = append(t.rows, rows[1:]...)
	if over := len(t.rows) - TailCap; over > 0 {
		t.from = t.rows[over-1].id
		t.rows = append([]tailRow(nil), t.rows[over:]...)
	}
	return nil
}

package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"syscall"
	"time"
)

// Client calls fleetd over its unix socket.
type Client struct {
	hc     *http.Client
	socket func() string // where to dial, found on each connection
	token  string
	human  string // the human's token, sent in HumanHeader: a human approved this call
	retry  time.Duration
	onDown func(err error, waited, bound time.Duration)
}

// RetryDown returns a client that, when fleetd is down (nothing listens on the socket,
// or there is no socket), keeps trying for up to bound with backoff before it gives up
// with a *DownError. onDown, if set, hears of the wait when a call first finds fleetd down
// and every 5 s after, per call: calls run concurrently in the MCP server. Only a call that never
// reached fleetd is retried; an answered error never is, so a retry can never act twice.
func (c *Client) RetryDown(bound time.Duration, onDown func(err error, waited, bound time.Duration)) *Client {
	d := *c
	d.retry, d.onDown = bound, onDown
	return &d
}

// Retry is how long a call keeps trying a fleetd that is down.
func (c *Client) Retry() time.Duration { return c.retry }

// DownError is a call that never reached fleetd, for as long as the client was willing to try.
type DownError struct {
	Socket string
	Waited time.Duration
	Err    error
}

func (e *DownError) Error() string {
	return fmt.Sprintf("fleetd is down: nothing answered on %s for %s (%v)", e.Socket, e.Waited.Round(100*time.Millisecond), e.Err)
}

func (e *DownError) Unwrap() error { return e.Err }

// IsDown says whether err is a call that did not reach fleetd at all: the socket is
// missing, or nothing listens on it (a stopped or restarting daemon).
func IsDown(err error) bool {
	return errors.Is(err, syscall.ECONNREFUSED) || errors.Is(err, syscall.ENOENT)
}

// ApprovedBy returns a client whose calls carry the human's approval.
func (c *Client) ApprovedBy(humanToken string) *Client {
	d := *c
	d.human = humanToken
	return &d
}

// NewClient returns a client for the socket; token may be empty (human view).
func NewClient(socket, token string) *Client {
	return newClient(func() string { return socket }, token)
}

// NewDirClient returns a client for the fleetd of the .fleet directory dir. It finds the
// socket (SocketPath) on every connection, not once: a session that outlives a fleetd
// restart on another socket_path reaches the new daemon (surface review F4).
func NewDirClient(dir, token string) *Client {
	return newClient(func() string { return SocketPath(dir) }, token)
}

func newClient(socket func() string, token string) *Client {
	tr := &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		var d net.Dialer
		return d.DialContext(ctx, "unix", socket())
	}}
	return &Client{hc: &http.Client{Transport: tr}, socket: socket, token: token}
}

// Error is a request fleetd refused as an error (not a lease denial).
type Error struct {
	Status  int
	Message string
}

func (e *Error) Error() string { return fmt.Sprintf("fleetd: %s (HTTP %d)", e.Message, e.Status) }

// Call sends in as JSON and decodes the reply into out. It returns the HTTP
// status: 200 for success, 409 for a denial (decoded into out). Any reply
// carrying an error message comes back as *Error.
func (c *Client) Call(ctx context.Context, method, path, key string, in, out any) (int, error) {
	var payload []byte
	if in != nil {
		b, err := json.Marshal(in)
		if err != nil {
			return 0, fmt.Errorf("encode request: %w", err)
		}
		payload = b
	}
	start, pause, told := time.Now(), 100*time.Millisecond, -time.Hour
	var resp *http.Response
	for {
		var body io.Reader
		if payload != nil {
			body = bytes.NewReader(payload)
		}
		req, err := http.NewRequestWithContext(ctx, method, "http://fleetd"+path, body)
		if err != nil {
			return 0, fmt.Errorf("build request: %w", err)
		}
		if c.token != "" {
			req.Header.Set("Authorization", "Bearer "+c.token)
		}
		if key != "" {
			req.Header.Set("Idempotency-Key", key)
		}
		if c.human != "" {
			req.Header.Set(HumanHeader, c.human)
		}
		if via := overlapsAsked(ctx); via != "" {
			req.Header.Set(OverlapsHeader, via)
		}
		resp, err = c.hc.Do(req)
		if err == nil {
			break
		}
		waited := time.Since(start)
		if !IsDown(err) || c.retry <= 0 {
			return 0, fmt.Errorf("call fleetd (is it running?): %w", err)
		}
		if waited >= c.retry || ctx.Err() != nil {
			return 0, &DownError{Socket: c.socket(), Waited: waited, Err: err}
		}
		if c.onDown != nil && waited-told >= 5*time.Second {
			c.onDown(err, waited, c.retry)
			told = waited
		}
		select { // backoff: 0.1 s doubling to 2 s, never past the bound
		case <-time.After(min(pause, c.retry-waited)):
		case <-ctx.Done():
			return 0, &DownError{Socket: c.socket(), Waited: time.Since(start), Err: err}
		}
		pause = min(2*pause, 2*time.Second)
	}
	defer func() { _ = resp.Body.Close() }()
	readWarning(ctx, resp.Header)
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return resp.StatusCode, fmt.Errorf("read reply: %w", err)
	}
	var eb errorBody
	if json.Unmarshal(raw, &eb) == nil && eb.Error != "" {
		return resp.StatusCode, &Error{Status: resp.StatusCode, Message: eb.Error}
	}
	if out != nil {
		if err := json.Unmarshal(raw, out); err != nil {
			return resp.StatusCode, fmt.Errorf("decode reply: %w", err)
		}
	}
	return resp.StatusCode, nil
}

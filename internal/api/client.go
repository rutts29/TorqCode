package api

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
)

// Client calls fleetd over its unix socket.
type Client struct {
	hc    *http.Client
	token string
	human string // the human's token, sent in HumanHeader: a human approved this call
}

// ApprovedBy returns a client whose calls carry the human's approval.
func (c *Client) ApprovedBy(humanToken string) *Client {
	d := *c
	d.human = humanToken
	return &d
}

// NewClient returns a client for the socket; token may be empty (human view).
func NewClient(socket, token string) *Client {
	tr := &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		var d net.Dialer
		return d.DialContext(ctx, "unix", socket)
	}}
	return &Client{hc: &http.Client{Transport: tr}, token: token}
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
	var body io.Reader
	if in != nil {
		b, err := json.Marshal(in)
		if err != nil {
			return 0, fmt.Errorf("encode request: %w", err)
		}
		body = bytes.NewReader(b)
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
	resp, err := c.hc.Do(req)
	if err != nil {
		return 0, fmt.Errorf("call fleetd (is it running?): %w", err)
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

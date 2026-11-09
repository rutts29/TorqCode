package engine

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/rutts29/fleet/internal/eventlog"
)

// A log from an older fleetd is read; one from a newer fleetd is refused with the versions named.
func TestDecodeReadsOlderVersionsAndRefusesNewer(t *testing.T) {
	row := eventlog.Event{ID: 7, Type: "job_submitted", Payload: json.RawMessage(`{}`)}
	for v := oldestSchemaVersion; v <= schemaVersion; v++ {
		row.SchemaVersion = v
		if _, err := decode(row); err != nil {
			t.Fatalf("version %d: %v", v, err)
		}
	}
	for _, v := range []int{oldestSchemaVersion - 1, schemaVersion + 1} {
		row.SchemaVersion = v
		_, err := decode(row)
		if err == nil || !strings.Contains(err.Error(), "schema version") {
			t.Fatalf("version %d: want a refusal, got %v", v, err)
		}
	}
}

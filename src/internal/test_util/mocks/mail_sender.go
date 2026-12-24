package mocks

import (
	"context"
	"sync"

	"github.com/google/uuid"
)

// RecordingMailSender replaces only delivery in local integration checks.
// Real BDD E2E tests use Gmail SMTP and IMAP instead.
type RecordingMailSender struct {
	mu      sync.Mutex
	codes   map[uuid.UUID]string
	failure error
}

func NewRecordingMailSender() *RecordingMailSender {
	return &RecordingMailSender{codes: make(map[uuid.UUID]string)}
}
func (m *RecordingMailSender) Send(_ context.Context, _ string, id uuid.UUID, _ string, code string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.failure != nil {
		return m.failure
	}
	m.codes[id] = code
	return nil
}
func (m *RecordingMailSender) Code(id uuid.UUID) string {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.codes[id]
}
func (m *RecordingMailSender) FailWith(err error) { m.mu.Lock(); defer m.mu.Unlock(); m.failure = err }

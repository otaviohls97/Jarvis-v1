package main

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"fmt"
	"regexp"
	"sync"
	"time"
	"unicode/utf8"

	whatsmeow "github.com/polymorfa/hypermeow"
	waE2E "github.com/polymorfa/hypermeow/proto/waE2E"
	"github.com/polymorfa/hypermeow/types"
	"github.com/polymorfa/hypermeow/types/events"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/reflect/protoreflect"
)

var messageIDPattern = regexp.MustCompile(`^[A-Za-z0-9._:-]{1,512}$`)

type messageTransport struct {
	wa      *whatsmeow.Client
	allowed map[string]bool
	db      *sql.DB
	mu      sync.Mutex
	readyAt time.Time
	synced  bool
	started bool
	window  time.Time
	count   int
	emit    func(string, map[string]any)
}

// Never process the server's offline queue as live commands. If the server
// does not announce completion, messaging remains disabled rather than guessing.
func (m *messageTransport) connectionEvent(event any) {
	m.mu.Lock()
	defer m.mu.Unlock()
	switch event.(type) {
	case *events.Disconnected, *events.OfflineSyncPreview:
		m.synced = false
		m.readyAt = time.Time{}
		if m.started {
			m.emit("messaging_unavailable", nil)
		}
	case *events.Connected:
		if m.started && m.synced && m.wa.IsConnected() {
			m.readyAt = time.Now()
			m.emit("messaging_ready", nil)
		}
	case *events.OfflineSyncCompleted:
		m.synced = true
		if m.started && m.wa.IsConnected() {
			m.readyAt = time.Now()
			m.emit("messaging_ready", nil)
		}
	}
}

func (m *messageTransport) start() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.started = true
	if m.synced && m.wa.IsConnected() {
		m.readyAt = time.Now()
		m.emit("messaging_ready", nil)
	} else {
		m.emit("messaging_unavailable", nil)
	}
}

func openMessageTransport(wa *whatsmeow.Client, allowed map[string]bool, dsn string, emit func(string, map[string]any)) (*messageTransport, error) {
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	_, err = db.Exec(`CREATE TABLE IF NOT EXISTS jarvis_seen_messages (digest BLOB PRIMARY KEY, seen INTEGER NOT NULL)`)
	if err == nil {
		_, err = db.Exec(`CREATE INDEX IF NOT EXISTS jarvis_seen_messages_time ON jarvis_seen_messages(seen)`)
	}
	if err != nil {
		_ = db.Close()
		return nil, err
	}
	return &messageTransport{wa: wa, allowed: allowed, db: db, emit: emit}, nil
}

// Only authenticated, fresh direct messages in LID addressing mode are accepted.
// History, retries, edits, wrappers, context-bearing and media messages are excluded.
func textEvent(evt *events.Message, allowed map[string]bool, readyAt, now time.Time) (string, string, string, bool) {
	if evt == nil || evt.Message == nil || evt.SourceWebMsg != nil || evt.UnavailableRequestID != "" ||
		evt.RetryCount != 0 || evt.IsEdit || evt.IsEphemeral || evt.IsViewOnce ||
		evt.IsViewOnceV2 || evt.IsViewOnceV2Extension || evt.IsDocumentWithCaption || evt.IsBotInvoke ||
		evt.Info.IsFromMe || evt.Info.IsGroup || evt.Info.DeviceSentMeta != nil ||
		evt.Info.Timestamp.Before(readyAt) || evt.Info.Timestamp.Before(now.Add(-2*time.Minute)) ||
		evt.Info.Timestamp.After(now.Add(30*time.Second)) {
		return "", "", "", false
	}
	sender := evt.Info.Sender.ToNonAD().String()
	if !lidPattern.MatchString(sender) || !allowed[sender] || evt.Info.Chat.ToNonAD().String() != sender {
		return "", "", "", false
	}
	id := string(evt.Info.ID)
	if !messageIDPattern.MatchString(id) {
		return "", "", "", false
	}
	// Refuse any mixed protobuf content or context; quoted and forwarded messages
	// are not commands even if their visible text resembles one.
	msg := evt.Message
	var text string
	fieldCount := 0
	msg.ProtoReflect().Range(func(field protoreflect.FieldDescriptor, _ protoreflect.Value) bool {
		if field.Name() == "messageContextInfo" {
			return true
		}
		fieldCount++
		return true
	})
	if fieldCount != 1 {
		return "", "", "", false
	}
	if metadata := msg.GetMessageContextInfo(); metadata != nil {
		safe := true
		metadata.ProtoReflect().Range(func(field protoreflect.FieldDescriptor, _ protoreflect.Value) bool {
			switch field.Name() {
			case "deviceListMetadata", "deviceListMetadataVersion", "messageSecret", "paddingBytes", "reportingTokenVersion":
			default:
				safe = false
			}
			return safe
		})
		if !safe {
			return "", "", "", false
		}
	}
	if msg.Conversation != nil {
		text = msg.GetConversation()
	} else if ext := msg.GetExtendedTextMessage(); ext != nil && ext.ContextInfo == nil {
		text = ext.GetText()
	} else {
		return "", "", "", false
	}
	if text == "" || !utf8.ValidString(text) || len([]rune(text)) > 4000 {
		return "", "", "", false
	}
	return sender, id, text, true
}

func (m *messageTransport) incoming(evt *events.Message) {
	m.mu.Lock()
	readyAt := m.readyAt
	now := time.Now()
	if now.Sub(m.window) >= time.Minute {
		m.window, m.count = now, 0
	}
	if readyAt.IsZero() || !m.wa.IsConnected() || m.count >= 120 {
		m.mu.Unlock()
		return
	}
	m.count++
	m.mu.Unlock()
	sender, id, text, ok := textEvent(evt, m.allowed, readyAt, now)
	if !ok {
		return
	}
	claimed, err := m.claim(sender, id)
	if err != nil {
		m.emit("error", map[string]any{"message": "Message replay protection unavailable; message ignored."})
		return
	}
	if !claimed {
		return
	}
	m.emit("message", map[string]any{"sender": sender, "id": id, "text": text})
}

func (m *messageTransport) claim(sender, id string) (bool, error) {
	digest := sha256.Sum256([]byte(sender + "\x00" + id))
	result, err := m.db.Exec(`INSERT OR IGNORE INTO jarvis_seen_messages(digest, seen) VALUES (?, ?)`, digest[:], time.Now().Unix())
	if err != nil {
		return false, err
	}
	n, err := result.RowsAffected()
	if err != nil {
		return false, err
	}
	_, _ = m.db.Exec(`DELETE FROM jarvis_seen_messages WHERE seen < ?`, time.Now().Add(-24*time.Hour).Unix())
	return n == 1, nil
}

func (m *messageTransport) send(ctx context.Context, lid, text string) error {
	if !m.allowed[lid] || !lidPattern.MatchString(lid) || text == "" || !utf8.ValidString(text) || len([]rune(text)) > 1000 {
		return fmt.Errorf("invalid or unauthorized message")
	}
	jid, err := types.ParseJID(lid)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	_, err = m.wa.SendMessage(ctx, jid, &waE2E.Message{Conversation: proto.String(text)})
	return err
}

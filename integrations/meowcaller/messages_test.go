package main

import (
	"database/sql"
	"fmt"
	"os"
	"testing"
	"time"

	waE2E "github.com/polymorfa/hypermeow/proto/waE2E"
	waWeb "github.com/polymorfa/hypermeow/proto/waWeb"
	"github.com/polymorfa/hypermeow/types"
	"github.com/polymorfa/hypermeow/types/events"
	"google.golang.org/protobuf/proto"
)

func TestOnlyFreshDirectPlainText(t *testing.T) {
	now := time.Now()
	peer := types.NewJID("123", "lid")
	base := events.Message{
		Info:    types.MessageInfo{MessageSource: types.MessageSource{Chat: peer, Sender: peer}, ID: "id123", Timestamp: now},
		Message: &waE2E.Message{Conversation: proto.String("/task research hello")},
	}
	allowed := map[string]bool{"123@lid": true}
	check := func(e *events.Message) bool {
		_, _, _, ok := textEvent(e, allowed, now.Add(-time.Second), now)
		return ok
	}
	if !check(&base) {
		t.Fatal("fresh direct text rejected")
	}
	withMetadata := base
	withMetadata.Message = &waE2E.Message{
		Conversation:       proto.String("hello"),
		MessageContextInfo: &waE2E.MessageContextInfo{MessageSecret: []byte{1, 2}},
	}
	if !check(&withMetadata) {
		t.Fatal("ordinary message metadata rejected")
	}
	for name, modify := range map[string]func(*events.Message){
		"group":        func(e *events.Message) { e.Info.IsGroup = true },
		"own":          func(e *events.Message) { e.Info.IsFromMe = true },
		"other sender": func(e *events.Message) { e.Info.Sender = types.NewJID("999", "lid") },
		"other chat":   func(e *events.Message) { e.Info.Chat = types.NewJID("123", "s.whatsapp.net") },
		"history":      func(e *events.Message) { e.SourceWebMsg = &waWeb.WebMessageInfo{} },
		"retry":        func(e *events.Message) { e.RetryCount = 1 },
		"old":          func(e *events.Message) { e.Info.Timestamp = now.Add(-3 * time.Minute) },
		"edit":         func(e *events.Message) { e.IsEdit = true },
		"media":        func(e *events.Message) { e.Message = &waE2E.Message{ImageMessage: &waE2E.ImageMessage{}} },
		"forwarded": func(e *events.Message) {
			e.Message = &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{
				Text: proto.String("hello"), ContextInfo: &waE2E.ContextInfo{IsForwarded: proto.Bool(true)},
			}}
		},
	} {
		t.Run(name, func(t *testing.T) {
			e := base
			modify(&e)
			if check(&e) {
				t.Fatal("unsafe event accepted")
			}
		})
	}
}

func TestReplayClaimSurvivesTransportRecreation(t *testing.T) {
	path := fmt.Sprintf(".replay-test-%d.db", os.Getpid())
	defer os.Remove(path)
	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`CREATE TABLE jarvis_seen_messages (digest BLOB PRIMARY KEY, seen INTEGER NOT NULL)`); err != nil {
		t.Fatal(err)
	}

	first := &messageTransport{db: db}
	ok, err := first.claim("123@lid", "id")
	if err != nil || !ok {
		t.Fatalf("first: %v %v", ok, err)
	}

	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	db, err = sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	restarted := &messageTransport{db: db}
	ok, err = restarted.claim("123@lid", "id")
	if err != nil || ok {
		t.Fatalf("replayed: %v %v", ok, err)
	}
}

func TestOfflineSyncFailsClosed(t *testing.T) {
	var eventsSeen []string
	m := &messageTransport{
		started: true, synced: true, readyAt: time.Now(),
		emit: func(name string, _ map[string]any) { eventsSeen = append(eventsSeen, name) },
	}
	m.connectionEvent(&events.OfflineSyncPreview{})
	if m.synced || !m.readyAt.IsZero() || len(eventsSeen) != 1 || eventsSeen[0] != "messaging_unavailable" {
		t.Fatal("offline sync did not disable messaging")
	}
	m.start()
	if !m.readyAt.IsZero() || eventsSeen[len(eventsSeen)-1] != "messaging_unavailable" {
		t.Fatal("messaging enabled without sync completion")
	}
}

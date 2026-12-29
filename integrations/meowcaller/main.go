// Jarvis adapter for github.com/purpshell/meowcaller (MIT).
// The WhatsApp protocol implementation remains in the upstream dependencies.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	whatsmeow "github.com/polymorfa/hypermeow"
	"github.com/polymorfa/hypermeow/store/sqlstore"
	"github.com/polymorfa/hypermeow/types"
	"github.com/polymorfa/hypermeow/types/events"
	"github.com/purpshell/meowcaller"
	_ "modernc.org/sqlite"
)

type command struct {
	Action    string   `json:"action"`
	Allowlist []string `json:"allowlist"`
	ID        string   `json:"id"`
	Messaging bool     `json:"messaging"`
	Target    string   `json:"target"`
	Text      string   `json:"text"`
}

var lidPattern = regexp.MustCompile(`^[0-9]{1,20}@lid$`)

func validateAllowlist(ids []string) (map[string]bool, error) {
	if len(ids) > 100 {
		return nil, errors.New("provide at most 100 exact numeric @lid identifiers")
	}
	allowed := make(map[string]bool, len(ids))
	for _, id := range ids {
		if !lidPattern.MatchString(id) {
			return nil, fmt.Errorf("invalid caller identifier %q: use numeric @lid", id)
		}
		allowed[id] = true
	}
	return allowed, nil
}

func allowedOffer(allowed map[string]bool, offer meowcaller.IncomingOffer) bool {
	if offer.Group || offer.Video || offer.Creator.IsEmpty() || offer.From.IsEmpty() {
		return false
	}
	from := offer.From.ToNonAD().String()
	creator := offer.Creator.ToNonAD().String()
	return from == creator && allowed[creator]
}

type bridge struct {
	mu       sync.Mutex
	outputMu sync.Mutex
	pending  *meowcaller.Call
	active   *meowcaller.Call
	timer    *time.Timer
	mic      meowcaller.AudioSource
	speaker  meowcaller.AudioSink
	messages *messageTransport
}

func (b *bridge) emit(event string, fields map[string]any) {
	b.outputMu.Lock()
	defer b.outputMu.Unlock()
	if fields == nil {
		fields = make(map[string]any)
	}
	fields["event"] = event
	_ = json.NewEncoder(os.Stdout).Encode(fields)
}

func (b *bridge) incoming(call *meowcaller.Call) {
	b.mu.Lock()
	if b.pending != nil || b.active != nil {
		b.mu.Unlock()
		go call.Reject()
		return
	}
	b.pending = call
	call.OnEnd(func(reason string) { b.ended(call, reason) })
	b.timer = time.AfterFunc(25*time.Second, func() { b.decline(call.ID()) })
	b.emit("incoming", map[string]any{"id": call.ID(), "peer": call.Peer().ToNonAD().String()})
	b.mu.Unlock()
}

func (b *bridge) ended(call *meowcaller.Call, reason string) {
	b.mu.Lock()
	if b.pending != call && b.active != call {
		b.mu.Unlock()
		return
	}
	if b.timer != nil {
		b.timer.Stop()
	}
	b.pending, b.active = nil, nil
	mic, speaker := b.mic, b.speaker
	b.mic, b.speaker = nil, nil
	b.emit("ended", map[string]any{"id": call.ID(), "reason": reason})
	b.mu.Unlock()
	if mic != nil {
		_ = mic.Close()
	}
	if speaker != nil {
		_ = speaker.Close()
	}
}

func (b *bridge) decline(id string) {
	b.mu.Lock()
	call := b.pending
	if call == nil || call.ID() != id {
		b.mu.Unlock()
		return
	}
	b.pending = nil
	if b.timer != nil {
		b.timer.Stop()
	}
	b.emit("ended", map[string]any{"id": id, "reason": "declined or timed out"})
	b.mu.Unlock()
	if err := call.Reject(); err != nil {
		b.emit("error", map[string]any{"message": "Reject failed: " + err.Error()})
	}
}

func (b *bridge) answer(id string) {
	b.mu.Lock()
	call := b.pending
	if call == nil || call.ID() != id {
		b.mu.Unlock()
		b.emit("error", map[string]any{"message": "Call is no longer pending."})
		return
	}
	// Reserve the call before opening devices so timeout/another command cannot accept it.
	b.pending, b.active = nil, call
	if b.timer != nil {
		b.timer.Stop()
	}
	b.mu.Unlock()
	speaker, err := openSpeaker()
	if err != nil {
		b.failAnswer(call, "Speaker unavailable: "+err.Error())
		return
	}
	mic, err := openMic()
	if err != nil {
		_ = speaker.Close()
		b.failAnswer(call, "Microphone unavailable: "+err.Error())
		return
	}
	b.mu.Lock()
	if b.active != call {
		b.mu.Unlock()
		_ = mic.Close()
		_ = speaker.Close()
		return
	}
	b.mic, b.speaker = mic, speaker
	b.mu.Unlock()
	call.Receive(speaker)
	if err := call.Answer(); err != nil {
		b.failAnswer(call, "Answer failed: "+err.Error())
		return
	}
	b.mu.Lock()
	if b.active == call {
		call.Play(mic)
		b.emit("answered", map[string]any{"id": id})
		b.mu.Unlock()
	} else {
		b.mu.Unlock()
	}
}

func (b *bridge) failAnswer(call *meowcaller.Call, message string) {
	b.ended(call, message)
	_ = call.Reject()
	b.emit("error", map[string]any{"message": message})
}

func (b *bridge) stopCall() {
	b.mu.Lock()
	pending, active := b.pending, b.active
	b.mu.Unlock()
	if pending != nil {
		b.decline(pending.ID())
	}
	if active != nil {
		b.ended(active, "stopped")
		if err := active.Hangup(); err != nil {
			b.emit("error", map[string]any{"message": "Hangup failed: " + err.Error()})
		}
	}
}

func sessionPath() (string, error) {
	root, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	dir := filepath.Join(root, "Jarvis", "meowcaller")
	if err := os.MkdirAll(dir, 0700); err != nil {
		return "", err
	}
	realDir, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return "", err
	}
	if inGitRepository(realDir) {
		return "", errors.New("session directory must be outside any Git repository")
	}
	info, err := os.Lstat(dir)
	if err != nil {
		return "", err
	}
	if !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
		return "", errors.New("session directory must be a real directory")
	}
	if err := os.Chmod(dir, 0700); err != nil {
		return "", err
	}
	path := filepath.Join(dir, "session.db")
	if info, err := os.Lstat(path); err == nil {
		if !info.Mode().IsRegular() {
			return "", errors.New("session database must be a regular file")
		}
	} else if !os.IsNotExist(err) {
		return "", err
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return "", err
	}
	if err = file.Chmod(0600); err != nil {
		_ = file.Close()
		return "", err
	}
	if err = file.Close(); err != nil {
		return "", err
	}
	return path, nil
}

func inGitRepository(dir string) bool {
	for {
		if _, err := os.Lstat(filepath.Join(dir, ".git")); err == nil || !os.IsNotExist(err) {
			return true
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return false
		}
		dir = parent
	}
}

func run(ctx context.Context, b *bridge, allowed map[string]bool, messaging bool) error {
	path, err := sessionPath()
	if err != nil {
		return fmt.Errorf("session storage: %w", err)
	}
	// Use a file URL so spaces, '#' and '?' in user profile paths are escaped.
	dsn := (&urlPath{path}).dsn()
	container, err := sqlstore.New(ctx, "sqlite", dsn, nil)
	if err != nil {
		return fmt.Errorf("open session: %w", err)
	}
	defer container.Close()
	device, err := container.GetFirstDevice(ctx)
	if err != nil {
		return fmt.Errorf("load session: %w", err)
	}
	wa := whatsmeow.NewClient(device, nil)
	client := meowcaller.NewClient(wa, meowcaller.WithOfferGate(func(o meowcaller.IncomingOffer) bool {
		return allowedOffer(allowed, o)
	}))
	if err := client.HookError(); err != nil {
		return fmt.Errorf("call adapter: %w", err)
	}
	client.OnIncomingCall(b.incoming)
	var messages *messageTransport
	if messaging {
		messages, err = openMessageTransport(wa, allowed, dsn, b.emit)
		if err != nil {
			return fmt.Errorf("message replay protection: %w", err)
		}
		defer messages.db.Close()
		wa.AddEventHandler(func(event any) {
			if msg, ok := event.(*events.Message); ok {
				messages.incoming(msg)
			} else {
				messages.connectionEvent(event)
			}
		})
	}
	if device.ID == nil {
		qr, err := wa.GetQRChannel(ctx)
		if err != nil {
			return fmt.Errorf("pairing: %w", err)
		}
		if err := wa.Connect(); err != nil {
			return fmt.Errorf("connect: %w", err)
		}
		defer wa.Disconnect()
		for evt := range qr {
			if evt.Event == "code" {
				b.emit("qr", map[string]any{"code": evt.Code, "seconds": int(evt.Timeout.Seconds())})
			} else if evt.Event != "success" {
				b.emit("status", map[string]any{"message": "Pairing: " + evt.Event})
			}
		}
		b.emit("qr_clear", nil)
	} else {
		if err := wa.Connect(); err != nil {
			return fmt.Errorf("connect: %w", err)
		}
		defer wa.Disconnect()
	}
	deadline := time.NewTimer(60 * time.Second)
	defer deadline.Stop()
	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()
	for !wa.IsConnected() || !wa.IsLoggedIn() {
		select {
		case <-ctx.Done():
			return nil
		case <-deadline.C:
			return errors.New("connection timed out")
		case <-ticker.C:
		}
	}
	if wa.Store.PushName == "" {
		wa.Store.PushName = "Jarvis Calls"
	}
	if err := wa.SendPresence(ctx, types.PresenceAvailable); err != nil {
		b.emit("error", map[string]any{"message": "Presence failed: " + err.Error()})
	}
	b.emit("identity", map[string]any{"lid": wa.Store.GetLID().ToNonAD().String()})
	if messages != nil {
		b.mu.Lock()
		b.messages = messages
		b.mu.Unlock()
		b.emit("status", map[string]any{"message": "Connected; waiting for approved callers."})
		messages.start()
		defer func() {
			b.mu.Lock()
			b.messages = nil
			b.mu.Unlock()
		}()
	} else {
		b.emit("status", map[string]any{"message": "Connected; waiting for approved callers."})
	}
	<-ctx.Done()
	b.stopCall()
	return nil
}

func main() {
	b := &bridge{}
	scanner := bufio.NewScanner(os.Stdin)
	scanner.Buffer(make([]byte, 4096), 65536)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if !scanner.Scan() {
		return
	}
	var first command
	if err := json.Unmarshal(scanner.Bytes(), &first); err != nil || first.Action != "start" {
		b.emit("error", map[string]any{"message": "Expected start command."})
		return
	}
	allowed, err := validateAllowlist(first.Allowlist)
	if err != nil {
		b.emit("error", map[string]any{"message": err.Error()})
		return
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		if err := run(ctx, b, allowed, first.Messaging); err != nil {
			b.emit("error", map[string]any{"message": err.Error()})
		}
	}()
	go func() {
		for scanner.Scan() {
			var cmd command
			if json.Unmarshal(scanner.Bytes(), &cmd) != nil {
				continue
			}
			switch strings.ToLower(cmd.Action) {
			case "answer":
				b.answer(cmd.ID)
			case "reject":
				b.decline(cmd.ID)
			case "hangup":
				b.stopCall()
			case "send":
				b.mu.Lock()
				messages := b.messages
				b.mu.Unlock()
				if messages == nil {
					b.emit("error", map[string]any{"message": "Messaging is not connected."})
				} else if err := messages.send(ctx, cmd.Target, cmd.Text); err != nil {
					b.emit("error", map[string]any{"message": "WhatsApp message could not be sent."})
				} else {
					b.emit("sent", nil)
				}
			case "stop":
				cancel()
				return
			}
		}
		cancel()
	}()
	<-done
}

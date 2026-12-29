package main

import (
	"os"
	"strings"
	"testing"

	"github.com/polymorfa/hypermeow/types"
	"github.com/purpshell/meowcaller"
)

func TestAllowlistValidation(t *testing.T) {
	for _, invalid := range [][]string{
		{""}, {"123@s.whatsapp.net"}, {"123@lid ", "123@lid"},
		{"１２３@lid"}, {strings.Repeat("1", 21) + "@lid"},
	} {
		if _, err := validateAllowlist(invalid); err == nil {
			t.Errorf("accepted invalid allowlist %q", invalid)
		}
	}
	if _, err := validateAllowlist([]string{"123@lid"}); err != nil {
		t.Fatal(err)
	}
}

func TestGitDirectoryDetection(t *testing.T) {
	dir, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	if !inGitRepository(dir) {
		t.Fatal("adapter checkout should be inside a Git repository")
	}
}

func TestOfferGate(t *testing.T) {
	allowed, _ := validateAllowlist([]string{"123@lid"})
	peer := types.NewJID("123", "lid")
	other := types.NewJID("456", "lid")
	offer := meowcaller.IncomingOffer{From: peer, Creator: peer}
	if !allowedOffer(allowed, offer) {
		t.Fatal("allowed direct audio offer rejected")
	}
	for _, blocked := range []meowcaller.IncomingOffer{
		{From: peer, Creator: peer, Group: true},
		{From: peer, Creator: peer, Video: true},
		{From: peer, Creator: other},
		{From: other, Creator: other},
		{From: peer},
	} {
		if allowedOffer(allowed, blocked) {
			t.Errorf("accepted forbidden offer: %+v", blocked)
		}
	}
}

func TestSessionURLQuotesPath(t *testing.T) {
	dsn := (&urlPath{"/home/a b/#session.db"}).dsn()
	if !strings.Contains(dsn, "a%20b/%23session.db") {
		t.Fatalf("path not escaped: %s", dsn)
	}
}

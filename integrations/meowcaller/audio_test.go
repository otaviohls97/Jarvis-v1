package main

import (
	"io"
	"testing"

	"github.com/purpshell/meowcaller"
)

func TestAudioQueuesAreBoundedAndCloseStopsIO(t *testing.T) {
	done := make(chan struct{})
	sink := &speakerSink{audioDevice: &audioDevice{done: done}, frames: make(chan []float32, 1)}
	frame := make([]float32, meowcaller.FrameSamples)
	if err := sink.WriteFrame(frame); err != nil {
		t.Fatal(err)
	}
	frame[0] = 1
	if err := sink.WriteFrame(frame); err != nil {
		t.Fatal(err)
	}
	if got := (<-sink.frames)[0]; got != 0 {
		t.Fatal("sink did not copy the queued frame")
	}
	mic := &micSource{audioDevice: &audioDevice{done: done}, frames: make(chan []float32)}
	close(done)
	if _, err := mic.ReadFrame(); err != io.EOF {
		t.Fatalf("closed microphone: %v", err)
	}
	if err := sink.WriteFrame(frame); err != io.EOF {
		t.Fatalf("closed speaker: %v", err)
	}
}

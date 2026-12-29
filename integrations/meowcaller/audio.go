package main

import (
	"encoding/binary"
	"io"
	"math"
	"sync"

	"github.com/gen2brain/malgo"
	"github.com/purpshell/meowcaller"
)

// Device queues are intentionally bounded; nothing is written to disk.
type audioDevice struct {
	ctx    *malgo.AllocatedContext
	device *malgo.Device
	done   chan struct{}
	once   sync.Once
}

func (d *audioDevice) Close() error {
	d.once.Do(func() {
		close(d.done)
		_ = d.device.Stop()
		d.device.Uninit()
		_ = d.ctx.Uninit()
		d.ctx.Free()
	})
	return nil
}

func openDevice(capture bool, callback malgo.DataProc) (*audioDevice, error) {
	ctx, err := malgo.InitContext(nil, malgo.ContextConfig{}, nil)
	if err != nil {
		return nil, err
	}
	kind := malgo.Playback
	if capture {
		kind = malgo.Capture
	}
	config := malgo.DefaultDeviceConfig(kind)
	config.SampleRate = meowcaller.SampleRate
	if capture {
		config.Capture.Format, config.Capture.Channels = malgo.FormatS16, 1
	} else {
		config.Playback.Format, config.Playback.Channels = malgo.FormatS16, 1
	}
	device, err := malgo.InitDevice(ctx.Context, config, malgo.DeviceCallbacks{Data: callback})
	if err != nil {
		_ = ctx.Uninit()
		ctx.Free()
		return nil, err
	}
	if err = device.Start(); err != nil {
		device.Uninit()
		_ = ctx.Uninit()
		ctx.Free()
		return nil, err
	}
	return &audioDevice{ctx: ctx, device: device, done: make(chan struct{})}, nil
}

type micSource struct {
	*audioDevice
	frames chan []float32
}

func openMic() (meowcaller.AudioSource, error) {
	frames := make(chan []float32, 4)
	frame := make([]float32, 0, meowcaller.FrameSamples)
	dev, err := openDevice(true, func(_ []byte, input []byte, _ uint32) {
		for i := 0; i+1 < len(input); i += 2 {
			frame = append(frame, float32(int16(binary.LittleEndian.Uint16(input[i:])))/32768)
			if len(frame) == meowcaller.FrameSamples {
				select {
				case frames <- frame:
				default:
				}
				frame = make([]float32, 0, meowcaller.FrameSamples)
			}
		}
	})
	if err != nil {
		return nil, err
	}
	return &micSource{audioDevice: dev, frames: frames}, nil
}

func (m *micSource) ReadFrame() ([]float32, error) {
	select {
	case <-m.done:
		return nil, io.EOF
	default:
	}
	select {
	case <-m.done:
		return nil, io.EOF
	case frame := <-m.frames:
		return frame, nil
	}
}

type speakerSink struct {
	*audioDevice
	frames chan []float32
}

func openSpeaker() (meowcaller.AudioSink, error) {
	frames := make(chan []float32, 4)
	var current []float32
	dev, err := openDevice(false, func(output, _ []byte, _ uint32) {
		for i := 0; i+1 < len(output); i += 2 {
			if len(current) == 0 {
				select {
				case current = <-frames:
				default:
				}
			}
			var pcm int16
			if len(current) > 0 {
				sample := float64(current[0])
				current = current[1:]
				if math.IsNaN(sample) {
					sample = 0
				}
				sample = max(-1, min(1, sample))
				pcm = int16(sample * 32767)
			}
			binary.LittleEndian.PutUint16(output[i:], uint16(pcm))
		}
	})
	if err != nil {
		return nil, err
	}
	return &speakerSink{audioDevice: dev, frames: frames}, nil
}

func (s *speakerSink) WriteFrame(frame []float32) error {
	select {
	case <-s.done:
		return io.EOF
	default:
	}
	if len(frame) != meowcaller.FrameSamples {
		return io.ErrShortBuffer
	}
	copyOfFrame := append([]float32(nil), frame...)
	select {
	case <-s.done:
		return io.EOF
	case s.frames <- copyOfFrame:
	default:
	}
	return nil
}

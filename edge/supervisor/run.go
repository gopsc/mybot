package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"os/exec"
	"strconv"
	"sync/atomic"
	"time"
)

type Trace struct {
	Calls, Records uint32
	Hash           string
	Native         int
}

func (r Run) wire(device string) []byte {
	wire := make([]byte, 64)
	copy(wire, device)
	boot, _ := strconv.ParseUint(r.Boot, 10, 64)
	seq, _ := strconv.ParseUint(r.Seq, 10, 64)
	binary.BigEndian.PutUint64(wire[32:], boot)
	binary.BigEndian.PutUint64(wire[40:], seq)
	_, _ = hex.Decode(wire[48:], []byte(r.Run))
	return wire
}

// Store the exact target stream locally, independently of the lossy events
// snapshot. Verify each ordered call and its receipt before confirming it.
func (s *Service) exchange(r Run, to io.Writer, from io.Reader, play *atomic.Int64, confirmed *atomic.Uint32) (t Trace, err error) {
	ticket := r.wire(s.policy.Device)
	bridge := s.cfg.IO == "bridge"
	// Reserve a dispatch under the same short lock as stop and renew. Do
	// not hold it across peer I/O. An in-flight call can have taken effect.
	checkpoint := func(complete uint32) error {
		return locked(func(st *State) error {
			last := st.Last
			if last == nil || last.Ticket != r.Ticket || last.State != "running" {
				return errors.New("inactive")
			}
			if reason := s.watch(last, play.Load()); reason != "" {
				return errors.New(reason)
			}
			if complete > 0 {
				last.Calls = complete
				return st.save()
			}
			return nil
		})
	}
	invalid := errors.New("invalid_trace")
	start := append([]byte("FIXTURE\n"), ticket...)
	if bridge {
		start = append([]byte("RUN\n"), ticket...)
		buf := make([]byte, len(start))
		if _, e := io.ReadFull(os.Stdin, buf); e != nil || !bytes.Equal(buf, start) {
			return t, invalid
		}
	}
	log, err := os.OpenFile("trace.bin", os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0600)
	if err != nil {
		return t, err
	}
	defer log.Close()
	hash := sha256.New()
	trace := io.MultiWriter(log, hash)
	if err = checkpoint(0); err != nil {
		return t, err
	}
	if _, err = to.Write(start); err != nil {
		return t, err
	}
	pending := false
	total := 0
	var reply []byte
	for {
		data, e := readFrame(from, (8<<20)+69)
		total += len(data) + 4
		if e != nil || len(data) <= 69 || total > 64<<20 || !bytes.Equal(data[1:65], ticket) {
			return t, invalid
		}
		index := binary.BigEndian.Uint32(data[65:69])
		if err = writeFrame(trace, data); err != nil {
			return t, err
		}
		switch data[0] {
		case 'D':
			if pending || index != t.Calls+1 || len(data) > 69+4096 {
				return t, invalid
			}
			pending = true
			play.Store(now())
			if err = checkpoint(0); err != nil {
				return t, err
			}
		case 'A':
			if !pending || index != t.Calls+1 || len(data) > 69+16384 || (bridge && !bytes.Equal(data, reply)) {
				return t, invalid
			}
			if err = checkpoint(t.Calls + 1); err != nil {
				return t, err
			}
			t.Calls++
			confirmed.Store(t.Calls)
			pending = false
			play.Store(0)
		case 'R', 'E':
			if pending || index != t.Records+1 {
				return t, invalid
			}
		case 'T':
			if pending || len(data) != 70 || index != t.Records || data[69] > 4 {
				return t, invalid
			}
			t.Native = int(data[69])
			t.Hash = hex.EncodeToString(hash.Sum(nil))
			if err = log.Sync(); err != nil {
				return t, err
			}
		default:
			return t, invalid
		}
		if bridge {
			if err = writeFrame(os.Stdout, data); err != nil {
				return t, err
			}
			if data[0] == 'D' {
				reply, err = readFrame(os.Stdin, 69+16384)
				if err != nil || len(reply) <= 69 || reply[0] != 'A' || !bytes.Equal(reply[1:69], data[1:69]) {
					return t, invalid
				}
				if err = checkpoint(0); err != nil {
					return t, err
				}
				if err = writeFrame(to, reply); err != nil {
					return t, err
				}
			}
		}
		if data[0] == 'T' {
			var b [1]byte
			if _, e = from.Read(b[:]); e != io.EOF {
				return t, invalid
			}
			return t, nil
		}
		t.Records++
	}
}

func (s *Service) watch(r *Run, play int64) string {
	if r.State == "stopping" {
		return r.Reason
	}
	n := now()
	if n-r.Started >= int64(s.cfg.Limits.Run) {
		return "deadline"
	}
	if r.Remote && n >= r.Lease {
		return "lease_expired"
	}
	if play != 0 && n-play >= int64(s.cfg.Limits.Play) {
		return "play_timeout"
	}
	return ""
}
func (s *Service) execute(q Request, r Run, p Package) (Result, error) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(s.cfg.Limits.Run)*time.Millisecond)
	defer cancel()
	var play atomic.Int64
	var confirmed atomic.Uint32
	bridge := s.cfg.IO == "bridge"
	attached := false
	var result Trace
	var reason string
	var code *int
	err := locked(func(st *State) error {
		reason = s.watch(st.Last, 0)
		if reason != "" {
			return nil
		}
		st.Last.State = "running"
		return st.save()
	})
	if err != nil {
		return nil, err
	}
	if bridge && reason == "" {
		if err = s.reply(q, Result{"state": "running", "attached": true}, nil); err != nil {
			reason = "disconnected"
		}
		attached = true
	}
	if reason == "" {
		result, code, reason = s.run(ctx, cancel, r, p, &play, &confirmed)
	}
	var out Result
	err = locked(func(st *State) error {
		last := st.Last
		if last == nil || last.Ticket != r.Ticket {
			return errors.New("identity_lost")
		}
		last.End = now()
		last.Native = code
		last.Calls = max(last.Calls, confirmed.Load())
		last.Records = result.Records
		last.Trace = result.Hash
		if stopped := s.watch(last, play.Load()); stopped != "" {
			reason = stopped
		}
		last.Reason = reason
		switch reason {
		case "operator", "deadline", "lease_expired", "play_timeout":
			last.State = "cancelled"
		case "":
			last.State = "succeeded"
		default:
			last.State = "failed"
		}
		out = last.result()
		out["attached"] = attached
		return st.save()
	})
	return out, err
}

// The supervisor remains responsive even when the child or a bridge peer
// stops reading. Its one-shot process exits after recording terminal state.
func (s *Service) run(ctx context.Context, cancel context.CancelFunc, r Run, p Package, play *atomic.Int64, confirmed *atomic.Uint32) (Trace, *int, string) {
	cmd, err := s.command(ctx, p)
	if err != nil {
		return Trace{}, nil, "launch"
	}
	defer cmd.ExtraFiles[0].Close()
	in, err := cmd.StdinPipe()
	if err != nil {
		return Trace{}, nil, "stdin"
	}
	defer in.Close()
	rd, wr, err := os.Pipe()
	if err != nil {
		return Trace{}, nil, "stdout"
	}
	defer rd.Close()
	cmd.Stdout = wr
	err = cmd.Start()
	wr.Close()
	if err != nil {
		return Trace{}, nil, "launch"
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	type report struct {
		trace Trace
		err   error
	}
	finished := make(chan report, 1)
	go func() {
		t, e := s.exchange(r, in, rd, play, confirmed)
		finished <- report{t, e}
	}()
	ticker := time.NewTicker(10 * time.Millisecond)
	defer ticker.Stop()
	var result Trace
	var code *int
	reason := ""
	for finished != nil || done != nil {
		select {
		case x := <-finished:
			result = x.trace
			finished = nil
			if x.err != nil {
				reason = "trace"
			}
		case e := <-done:
			done = nil
			n := cmd.ProcessState.ExitCode()
			if n >= 0 && n <= 4 {
				code = &n
			}
			var exit *exec.ExitError
			if e != nil && (!errors.As(e, &exit) || code == nil) {
				reason = "process"
			}
		case <-ctx.Done():
			reason = "deadline"
		case <-ticker.C:
			err = locked(func(st *State) error {
				reason = s.watch(st.Last, play.Load())
				return nil
			})
			if err != nil {
				reason = "state_unavailable"
			}
		}
		if reason != "" {
			cancel()
			if done != nil {
				<-done
			}
			return result, code, reason
		}
	}
	if code == nil || result.Native != *code {
		return result, code, "status_mismatch"
	}
	if *code != 0 {
		return result, code, "runtime"
	}
	return result, code, ""
}

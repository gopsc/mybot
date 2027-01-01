package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"math"
	"os"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

type Result = map[string]any
type Service struct {
	policy       Policy
	cfg          Config
	owner, roles string
	remote       bool
}
type State struct {
	Boot, Next           uint64
	System, Slot, Active string
	Last                 *Run
}
type Ticket struct{ Boot, Seq, Run string }
type Run struct {
	Ticket
	Package, Owner, State, Reason string
	Remote                        bool
	Started, Lease, End           int64
	Renew                         uint64
	Native                        *int
	Calls, Records                uint32
	Trace                         string
}

func (r *Run) active() bool {
	return r != nil && (r.State == "accepted" || r.State == "running" || r.State == "stopping")
}
func (r *Run) result() Result {
	out := Result{"state": r.State, "boot": r.Boot, "seq": r.Seq, "run": r.Run, "package": r.Package, "reason": r.Reason,
		"native": r.Native, "calls": r.Calls, "records": r.Records, "trace_sha256": r.Trace}
	if r.End != 0 {
		out["elapsed_ms"] = r.End - r.Started
	}
	return out
}
func decimal(n uint64) string { return strconv.FormatUint(n, 10) }
func advance(value *uint64) error {
	if *value == math.MaxUint64 {
		return errors.New("exhausted")
	}
	*value++
	return nil
}
func (st *State) inactive() string {
	if st.Slot == "A" {
		return "B"
	}
	return "A"
}

// CLOCK_MONOTONIC, shared by independent SSH command processes on this boot.
func now() int64 {
	var ts syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&ts)), 0)
	if errno != 0 {
		panic(errno)
	}
	return ts.Nano() / 1e6
}
func lock(name string, nonblock bool) (*os.File, error) {
	f, err := os.OpenFile(name, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	how := syscall.LOCK_EX
	if nonblock {
		how |= syscall.LOCK_NB
	}
	if err = syscall.Flock(int(f.Fd()), how); err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}
func (st *State) save() error {
	raw, err := json.Marshal(st)
	if err != nil {
		return err
	}
	raw = append(raw, []byte("\n"+digest(raw))...)
	_ = os.Remove("state.new")
	if err = writeFile("state.new", raw); err != nil {
		return err
	}
	if err = os.Rename("state.new", "state.json"); err != nil {
		return err
	}
	return syncDir(".")
}

// The short state lock serializes updates. The execution lock survives until
// cleanup and detects a dead owner even if the OS itself has not rebooted.
func locked(fn func(*State) error) error {
	f, err := lock("state.lock", false)
	if err != nil {
		return err
	}
	defer f.Close()
	data, err := readFile("state.json", 16384)
	body, hash, _ := bytes.Cut(data, []byte("\n"))
	var st State
	if err != nil || digest(body) != string(hash) || json.Unmarshal(body, &st) != nil || st.Next == 0 || st.Boot == 0 ||
		st.System == "" || (st.Slot != "" && st.Slot != "A" && st.Slot != "B") ||
		(st.Slot == "" && st.Active != "") || (st.Slot != "" && !hexID(st.Active, 32)) {
		return errors.New("invalid_state")
	}
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return err
	}
	system := strings.TrimSpace(string(boot))
	changed := st.System != system
	if changed {
		if st.System != "initial" {
			if err = advance(&st.Boot); err != nil {
				return err
			}
			st.Next = 1
		}
		st.System = system
	}
	if st.Last.active() {
		owner, e := lock("execution.lock", true)
		if e == nil {
			owner.Close()
			st.Last.State = "interrupted"
			st.Last.Reason = "owner_lost"
			st.Last.End = 0
			changed = true
		} else if !errors.Is(e, syscall.EWOULDBLOCK) {
			return e
		}
	}
	if changed {
		if err = st.save(); err != nil {
			return err
		}
	}
	return fn(&st)
}
func (s *Service) describe(st *State) Result {
	r := Result{"state": "ready", "boot": decimal(st.Boot), "next": decimal(st.Next), "package": st.Active,
		"profile_sha256": digest(s.policy.Profile), "hal_sha256": s.policy.HAL, "io": s.cfg.IO,
		"lease_ms": s.cfg.Limits.Lease, "run_ms": s.cfg.Limits.Run}
	if st.Last.active() {
		r["state"] = st.Last.State
		r["active"] = st.Last.result()
	}
	return r
}

func (s *Service) request(q Request, upload *Package) (out Result, err error) {
	var job *os.File
	var p Package
	var accepted Run
	err = locked(func(st *State) error {
		r := st.Last
		switch q.Op {
		case "describe":
			out = s.describe(st)
			return nil
		case "stage", "activate":
			if r.active() {
				return errors.New("busy")
			}
			slot := st.inactive()
			if q.Op == "stage" {
				out = Result{"state": "staged", "package": q.Package}
				return upload.stage(slot)
			}
			candidate, e := s.load(slot, q.Package)
			if e != nil {
				return e
			}
			if e = s.selfTest(candidate); e != nil {
				return e
			}
			if e = advance(&st.Boot); e != nil {
				return e
			}
			st.Slot, st.Active, st.Next = slot, q.Package, 1
			out = s.describe(st)
			return st.save()
		case "start":
			if q.Allow {
				return errors.New("simulation_only")
			}
			if r != nil && r.Ticket == q.Ticket && r.Owner == s.owner && r.Package == q.Package && r.Remote == s.remote {
				out = r.result()
				out["duplicate"] = true
				return nil
			}
			if r.active() {
				return errors.New("busy")
			}
			if q.Boot != decimal(st.Boot) || q.Seq != decimal(st.Next) || st.Active != q.Package || st.Slot == "" {
				return errors.New("stale_start")
			}
			var e error
			p, e = s.load(st.Slot, q.Package)
			if e != nil {
				return e
			}
			if s.cfg.IO == "bridge" && q.Console {
				return errors.New("plant_required")
			}
			if e = advance(&st.Next); e != nil {
				return e
			}
			job, e = lock("execution.lock", true)
			if e != nil {
				return e
			}
			accepted = Run{Ticket: q.Ticket, Package: q.Package, Owner: s.owner, State: "accepted", Remote: s.remote, Started: now()}
			accepted.Lease = accepted.Started + int64(s.cfg.Limits.Lease)
			st.Last = &accepted
			return st.save()
		}
		if r == nil || r.Ticket != q.Ticket {
			return errors.New("unknown")
		}
		switch q.Op {
		case "stop":
			if r.active() && r.State != "stopping" {
				r.State = "stopping"
				r.Reason = "operator"
				if e := st.save(); e != nil {
					return e
				}
			}
		case "renew":
			n := now()
			if !s.remote || !r.Remote || r.Owner != s.owner || !r.active() || r.State == "stopping" || q.Counter <= r.Renew ||
				n >= r.Lease || n-r.Started >= int64(s.cfg.Limits.Run) {
				return errors.New("invalid_renewal")
			}
			r.Lease = n + int64(s.cfg.Limits.Lease)
			r.Renew = q.Counter
			if e := st.save(); e != nil {
				return e
			}
		case "events":
			// A single retained lifecycle snapshot. Collection never waits on observers.
			var seq uint64 = 1
			if r.State == "running" {
				seq = 2
			} else if r.State == "stopping" {
				seq = 3
			} else if !r.active() {
				seq = 4
			}
			out = Result{"state": r.State, "index": decimal(seq), "gap": q.After < seq-1}
			if q.After < seq {
				out["event"] = r.result()
			}
			return nil
		}
		out = r.result()
		return nil
	})
	if job != nil {
		defer job.Close()
		if err == nil {
			out, err = s.execute(q, accepted, p)
		}
	}
	return
}

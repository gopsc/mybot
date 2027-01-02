// mt-edge is a one-command Linux console or SSH forced command. Each
// connection carries one request. Independent connections can stop or renew.
package main

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
)

type Request struct {
	Ticket
	Op, ID, Package string
	Counter, After  uint64
	Allow, Console  bool
}

func readFrame(r io.Reader, limit int) ([]byte, error) {
	var n uint32
	if err := binary.Read(r, binary.BigEndian, &n); err != nil {
		return nil, errors.New("truncated")
	}
	if n == 0 || n > uint32(limit) {
		return nil, errors.New("bad_length")
	}
	data := make([]byte, n)
	if _, err := io.ReadFull(r, data); err != nil {
		return nil, errors.New("truncated")
	}
	return data, nil
}
func writeFrame(w io.Writer, b []byte) error {
	if err := binary.Write(w, binary.BigEndian, uint32(len(b))); err != nil {
		return err
	}
	_, err := w.Write(b)
	return err
}
func counter(m object, k string, zero bool) (uint64, error) {
	value := str(m, k)
	n, e := strconv.ParseUint(value, 10, 64)
	if e != nil || value != decimal(n) || (!zero && n == 0) {
		return 0, errors.New("invalid_counter")
	}
	return n, nil
}
func (s *Service) parse(raw []byte) (q Request, err error) {
	m, err := decode(raw, 0)
	if err != nil {
		return q, err
	}
	q.Op = str(m, "op")
	q.ID = str(m, "request_id")
	if string(m["v"]) != "1" || str(m, "device") != s.policy.Device || !hexID(q.ID, 16) {
		return q, errors.New("invalid_identity")
	}
	keys := []string{"v", "op", "request_id", "device"}
	role := "observe"
	switch q.Op {
	case "describe":
	case "activate", "stage":
		role = "install"
	case "status", "stop", "renew", "events", "start":
		keys = append(keys, "boot", "seq", "run")
		q.Ticket = Ticket{str(m, "boot"), str(m, "seq"), str(m, "run")}
		if !hexID(q.Run, 16) {
			return q, errors.New("invalid_run")
		}
		if _, err = counter(m, "boot", false); err != nil {
			return q, err
		}
		if _, err = counter(m, "seq", false); err != nil {
			return q, err
		}
		switch q.Op {
		case "stop":
			role = "stop"
		case "start":
			role = "run"
			keys = append(keys, "allow_hardware")
			if json.Unmarshal(m["allow_hardware"], &q.Allow) != nil {
				return q, errors.New("invalid_permission")
			}
		case "renew":
			role = "run"
			keys = append(keys, "counter")
			if q.Counter, err = counter(m, "counter", false); err != nil {
				return q, err
			}
		case "events":
			keys = append(keys, "after")
			if q.After, err = counter(m, "after", true); err != nil {
				return q, err
			}
		}
	default:
		return q, errors.New("unknown_operation")
	}
	if q.Op == "start" || role == "install" {
		keys = append(keys, "package")
		q.Package = str(m, "package")
		if !hexID(q.Package, 32) {
			return q, errors.New("invalid_package")
		}
	}
	if !fields(m, keys...) {
		return q, errors.New("unknown_fields")
	}
	if !slices.Contains(strings.Split(s.roles, ","), role) {
		return q, errors.New("forbidden")
	}
	return q, nil
}
func (s *Service) reply(q Request, out Result, err error) error {
	if err != nil {
		out = Result{"state": "unknown", "error": err.Error()}
	}
	out["v"] = 1
	out["op"] = q.Op
	out["request_id"] = q.ID
	out["device"] = s.policy.Device
	out["ok"] = err == nil
	data, e := json.Marshal(out)
	if e != nil || len(data) > 4096 {
		return errors.New("reply_overflow")
	}
	return writeFrame(os.Stdout, data)
}
func (s *Service) serve() error {
	raw, err := readFrame(os.Stdin, 4096)
	if err != nil {
		return err
	}
	q, err := s.parse(raw)
	var p Package
	if err == nil && q.Op == "stage" {
		p, err = s.receive(os.Stdin, q.Package)
	}
	var out Result
	if err == nil {
		out, err = s.request(q, &p)
	}
	if q.Op == "start" && s.cfg.IO == "bridge" && out != nil && out["attached"] == true {
		if err != nil || out["state"] != "succeeded" {
			return errors.New("bridge_failed")
		}
		return nil
	}
	return s.reply(q, out, err)
}

// Offline console operations use the same state, slot and admission logic.
func (s *Service) console(args []string) (Result, error) {
	if s.remote || len(args) == 0 {
		return nil, errors.New("expected describe, install, start, status, events, stop or serve")
	}
	q := Request{Op: args[0], Console: true}
	switch q.Op {
	case "describe":
		return s.request(q, nil)
	case "install":
		if len(args) != 2 {
			return nil, errors.New("package_directory_required")
		}
		p, err := s.load(args[1], "")
		if err != nil {
			return nil, err
		}
		q.Op = "stage"
		q.Package = digest(p.manifest)
		if _, err = s.request(q, &p); err != nil {
			return nil, err
		}
		q.Op = "activate"
		return s.request(q, nil)
	case "start", "status", "events", "stop":
		opts := flag.NewFlagSet(q.Op, flag.ContinueOnError)
		opts.StringVar(&q.Package, "package", "", "package ID")
		opts.StringVar(&q.Run, "run", "", "run ID")
		opts.StringVar(&q.Boot, "boot", "", "boot epoch")
		opts.StringVar(&q.Seq, "seq", "", "start sequence")
		opts.Uint64Var(&q.After, "after", 0, "last event")
		if opts.Parse(args[1:]) != nil || opts.NArg() != 0 || !hexID(q.Run, 16) {
			return nil, errors.New("invalid_ticket")
		}
		if q.Op == "start" {
			if !hexID(q.Package, 32) {
				return nil, errors.New("invalid_package")
			}
			if q.Boot == "" && q.Seq == "" {
				// Refuse reuse of the most recent run ID even when the operator
				// did not supply its original sequence after a lost acknowledgement.
				err := locked(func(st *State) error {
					if st.Last != nil && st.Last.Run == q.Run {
						q.Ticket = st.Last.Ticket
					} else {
						q.Boot = decimal(st.Boot)
						q.Seq = decimal(st.Next)
					}
					return nil
				})
				if err != nil {
					return nil, err
				}
			}
		}
		return s.request(q, nil)
	}
	return nil, errors.New("unknown_operation")
}

func main() {
	signal.Ignore(syscall.SIGPIPE)
	root := flag.String("root", ".", "private device state directory")
	s := Service{}
	flag.BoolVar(&s.remote, "remote", false, "require a renewable lease (SSH forced command)")
	flag.StringVar(&s.owner, "owner", "console", "locally authenticated operator identity")
	flag.StringVar(&s.roles, "roles", "observe,install,run,stop", "comma-separated operator permissions")
	flag.Parse()
	if flag.Arg(0) == "install" && flag.NArg() == 2 {
		path, err := filepath.Abs(flag.Arg(1))
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		flag.Args()[1] = path
	}
	if err := os.Chdir(*root); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	raw, err := readFile("policy.json", 16384)
	if err != nil || json.Unmarshal(raw, &s.policy) != nil || s.validatePolicy() != nil || s.owner == "" {
		fmt.Fprintln(os.Stderr, "invalid supervisor policy")
		os.Exit(1)
	}
	if flag.Arg(0) == "serve" {
		if err = s.serve(); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	out, err := s.console(flag.Args())
	if err != nil {
		out = Result{"state": "unknown", "error": err.Error()}
	}
	out["ok"] = err == nil
	out["device"] = s.policy.Device
	_ = json.NewEncoder(os.Stdout).Encode(out)
	if err != nil || (flag.Arg(0) == "start" && out["state"] != "succeeded") {
		os.Exit(1)
	}
}

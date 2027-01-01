package main

import (
	"bytes"
	"encoding/binary"
	"math"
	"strings"
	"testing"
)

func TestFrameBoundaries(t *testing.T) {
	for _, n := range []uint32{0, 1, 4096, 4097, math.MaxUint32} {
		var frame bytes.Buffer
		if err := binary.Write(&frame, binary.BigEndian, n); err != nil {
			t.Fatal(err)
		}
		frame.Write(make([]byte, min(n, 4096)))
		value, err := readFrame(&frame, 4096)
		want := n > 0 && n <= 4096
		if (err == nil) != want || (want && len(value) != int(n)) {
			t.Fatalf("length %v: %v", n, err)
		}
	}
}
func TestStrictRequest(t *testing.T) {
	s := Service{policy: Policy{Device: "test"}, roles: "observe"}
	fields := `"device":"test","op":"events","request_id":"123456789abcdef0123456789abcdef0","boot":"1","seq":"2","run":"a123456789abcdef0123456789abcdef","after":"0"`
	if _, err := s.parse([]byte(`{"v":1,` + fields + `}`)); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{`"v":1,"V":1`, `"v":1,"\\u0076":1`, `"v":2`, `"v":true`, `"v":1,"path":"A"`, `"v":1,"op":"events"`} {
		if _, err := s.parse([]byte("{" + bad + "," + fields + "}")); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
	for _, v := range []string{"00", "-1", " 0", "18446744073709551616", "1.0"} {
		if _, err := s.parse([]byte(`{"v":1,` + strings.Replace(fields, `"0"`, `"`+v+`"`, 1) + `}`)); err == nil {
			t.Errorf("accepted counter %s", v)
		}
	}
}
func TestNoWrap(t *testing.T) {
	n := uint64(math.MaxUint64 - 1)
	if advance(&n) != nil || advance(&n) == nil || n != math.MaxUint64 {
		t.Fatal("counter wrapped")
	}
}
func TestIndependentDeadlines(t *testing.T) {
	s := Service{}
	s.cfg.Limits.Run = 10000
	s.cfg.Limits.Play = 200
	r := &Run{State: "running", Started: now(), Lease: now() - 1}
	if s.watch(r, 0) != "" {
		t.Fatal("local start needs no network lease")
	}
	r.Remote = true
	if s.watch(r, 0) != "lease_expired" {
		t.Fatal("expired lease accepted")
	}
	r.Lease = now() + 5000
	if s.watch(r, now()-201) != "play_timeout" {
		t.Fatal("late reply accepted")
	}
	r.Started -= 10001
	if s.watch(r, 0) != "deadline" {
		t.Fatal("lease extended the absolute deadline")
	}
	r.State = "stopping"
	r.Reason = "operator"
	if s.watch(r, 0) != "operator" {
		t.Fatal("stop reason lost")
	}
}

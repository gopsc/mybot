// Linux simulation supervisor. The directory, policy and runner are trusted
// provisioning inputs. No management message supplies a path or command.
package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"syscall"
	"time"
	"unicode/utf8"
)

const slotLimit = 32 << 20

type Policy struct {
	Device, Key, HAL, Schema string
	Runner                   []string
	Profile                  json.RawMessage
}
type Config struct {
	IO     string
	Target struct{ Port, Board, Triple string }
	Limits struct {
		Run   uint32 `json:"run_ms"`
		Play  uint32 `json:"play_ms"`
		Lease uint32 `json:"lease_ms"`
	}
}
type Package struct{ manifest, signature, image []byte }

func digest(b []byte) string { return fmt.Sprintf("%x", sha256.Sum256(b)) }
func hexID(s string, n int) bool {
	b, err := hex.DecodeString(s)
	return err == nil && len(b) == n && hex.EncodeToString(b) == s && !bytes.Equal(b, make([]byte, n))
}

// Reject duplicate keys including escaped aliases, nested objects and unknown
// case variants. The wire protocol and manifest never contain JSON arrays.
type object = map[string]json.RawMessage

func decode(raw []byte, depth int) (object, error) {
	if depth > 6 || !utf8.Valid(raw) || !json.Valid(raw) {
		return nil, errors.New("invalid_json")
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	if t, _ := d.Token(); t != json.Delim('{') {
		return nil, errors.New("object_required")
	}
	m := object{}
	for d.More() {
		k, err := d.Token()
		if err != nil {
			return nil, err
		}
		key := k.(string)
		var v json.RawMessage
		if m[key] != nil || d.Decode(&v) != nil || v[0] == '[' || string(v) == "null" {
			return nil, errors.New("invalid_field")
		}
		if v[0] == '{' {
			if _, err = decode(v, depth+1); err != nil {
				return nil, err
			}
		}
		m[key] = v
	}
	return m, nil
}
func fields(m object, keys ...string) bool {
	if len(keys) != len(m) {
		return false
	}
	for _, k := range keys {
		if m[k] == nil {
			return false
		}
	}
	return true
}
func str(m object, key string) string { var s string; _ = json.Unmarshal(m[key], &s); return s }

func (s *Service) validatePolicy() error {
	p := s.policy
	if !regexp.MustCompile("^[a-zA-Z0-9_-]{1,32}$").MatchString(p.Device) || !hexID(p.Key, 32) ||
		!hexID(p.HAL, 32) || !hexID(p.Schema, 32) || json.Unmarshal(p.Profile, &s.cfg) != nil {
		return errors.New("invalid_policy")
	}
	c := s.cfg
	triples := map[string]string{"linux-armv7hf": "armv7-unknown-linux-gnueabihf", "linux-aarch64": "aarch64-unknown-linux-gnu", "bare-v7em": "thumbv7em-none-eabi", "rtos-v8m": "thumbv8m.main-none-eabi"}
	l := c.Limits
	if c.Target.Triple == "" || c.Target.Triple != triples[c.Target.Port] || c.Target.Board == "" ||
		(c.IO != "fixture" && c.IO != "bridge") || l.Play == 0 || l.Play >= l.Lease || l.Lease > l.Run {
		return errors.New("unsupported_profile")
	}
	if len(p.Runner) == 0 {
		if map[string]string{"arm": "linux-armv7hf", "arm64": "linux-aarch64"}[runtime.GOARCH] != c.Target.Port {
			return errors.New("target_mismatch")
		}
	} else if !filepath.IsAbs(p.Runner[0]) {
		return errors.New("invalid_runner")
	}
	return nil
}

func (s *Service) admit(p Package, id string) (int, string, error) {
	pk, _ := hex.DecodeString(s.policy.Key)
	if len(p.manifest) > 4096 || digest(p.manifest) != id || !ed25519.Verify(pk, p.manifest, p.signature) {
		return 0, "", errors.New("invalid_signature")
	}
	m, err := decode(p.manifest, 0)
	if err != nil || !fields(m, "format", "abi", "program", "cir_sha256", "schema_sha256", "inputs_sha256", "profile_sha256", "hal_sha256", "evidence_sha256", "target", "payload", "limits", "io") ||
		str(m, "format") != "mybot.edge/1" || string(m["abi"]) != "1" || str(m, "program") == "" {
		return 0, "", errors.New("invalid_manifest")
	}
	for _, k := range []string{"cir_sha256", "inputs_sha256", "evidence_sha256"} {
		if !hexID(str(m, k), 32) {
			return 0, "", errors.New("invalid_digest")
		}
	}
	profile, err := decode(s.policy.Profile, 0)
	if err != nil || str(m, "profile_sha256") != digest(s.policy.Profile) || str(m, "hal_sha256") != s.policy.HAL ||
		str(m, "schema_sha256") != s.policy.Schema {
		return 0, "", errors.New("policy_mismatch")
	}
	// The v1 builder writes canonical JSON. Compare complete signed subtrees.
	for _, k := range []string{"io", "target", "limits"} {
		if !bytes.Equal(m[k], profile[k]) {
			return 0, "", errors.New("profile_mismatch")
		}
	}
	body, err := decode(m["payload"], 0)
	kind := "elf"
	if port := s.cfg.Target.Port; port == "bare-v7em" || port == "rtos-v8m" {
		kind = "firmware"
	}
	var size int
	hash := str(body, "sha256")
	if err != nil || !fields(body, "kind", "bytes", "sha256") || str(body, "kind") != kind || !hexID(hash, 32) ||
		json.Unmarshal(body["bytes"], &size) != nil || size < 1 || size > slotLimit || (kind == "firmware" && size > 4<<20) {
		return 0, "", errors.New("invalid_payload")
	}
	return size, hash, nil
}

func readFile(path string, limit int64) ([]byte, error) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > limit {
		return nil, errors.New("invalid_file")
	}
	return os.ReadFile(path)
}
func (s *Service) load(dir, id string) (Package, error) {
	var p Package
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() {
		return p, errors.New("invalid_directory")
	}
	names, err := os.ReadDir(dir)
	if err != nil || len(names) != 3 {
		return p, errors.New("invalid_package")
	}
	p.manifest, err = readFile(filepath.Join(dir, "manifest.json"), 4096)
	if err != nil {
		return p, err
	}
	p.signature, err = readFile(filepath.Join(dir, "manifest.sig"), 64)
	if err != nil {
		return p, err
	}
	if id == "" {
		id = digest(p.manifest)
	}
	size, hash, err := s.admit(p, id)
	if err != nil {
		return p, err
	}
	p.image, err = readFile(filepath.Join(dir, "image"), int64(size))
	if err != nil || len(p.image) != size || digest(p.image) != hash {
		return p, errors.New("image_mismatch")
	}
	return p, nil
}
func (s *Service) receive(in io.Reader, id string) (Package, error) {
	var p Package
	var err error
	if p.manifest, err = readFrame(in, 4096); err != nil {
		return p, err
	}
	if p.signature, err = readFrame(in, 64); err != nil {
		return p, err
	}
	size, hash, err := s.admit(p, id)
	if err != nil {
		return p, err
	}
	p.image = make([]byte, 0, size)
	for len(p.image) < size {
		chunk, err := readFrame(in, min(4096, size-len(p.image)))
		if err != nil {
			return p, err
		}
		p.image = append(p.image, chunk...)
	}
	if digest(p.image) != hash {
		return p, errors.New("image_mismatch")
	}
	return p, nil
}

func syncDir(path string) error {
	dir, err := os.Open(path)
	if err != nil {
		return err
	}
	defer dir.Close()
	return dir.Sync()
}
func writeFile(path string, body []byte) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	defer f.Close()
	if _, err = f.Write(body); err != nil {
		return err
	}
	return f.Sync()
}

func (p Package) stage(slot string) error {
	// Only the inactive slot can be replaced. The active slot and its pointer
	// remain intact until the self-test succeeds and the new state is durable.
	tmp, err := os.MkdirTemp(".", ".upload-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	for name, data := range map[string][]byte{"manifest.json": p.manifest, "manifest.sig": p.signature, "image": p.image} {
		if err = writeFile(filepath.Join(tmp, name), data); err != nil {
			return err
		}
	}
	if err = syncDir(tmp); err != nil {
		return err
	}
	if err = os.RemoveAll(slot); err != nil {
		return err
	}
	if err = os.Rename(tmp, slot); err != nil {
		return err
	}
	return syncDir(".")
}

// Launch the verified bytes from an unlinked read-only file descriptor.
// Replacing a slot path after admission cannot change this execution.
func (s *Service) command(ctx context.Context, p Package) (*exec.Cmd, error) {
	f, err := os.CreateTemp(".", ".exec-")
	if err != nil {
		return nil, err
	}
	defer os.Remove(f.Name())
	defer f.Close()
	if _, err = f.Write(p.image); err != nil {
		return nil, err
	}
	if err = f.Chmod(0500); err != nil {
		return nil, err
	}
	image, err := os.Open(f.Name())
	if err != nil {
		return nil, err
	}
	argv := append(s.policy.Runner, "/proc/self/fd/3")
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
	cmd.ExtraFiles = []*os.File{image}
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGKILL}
	cmd.Stderr = os.Stderr
	return cmd, nil
}
func (s *Service) selfTest(p Package) error {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cmd, err := s.command(ctx, p)
	if err != nil {
		return err
	}
	defer cmd.ExtraFiles[0].Close()
	cmd.Stdin = bytes.NewBufferString("SELFTEST\n")
	out, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	b, err := io.ReadAll(io.LimitReader(out, 4))
	if err != nil || string(b) != "OK\n" {
		cancel()
	}
	if cmd.Wait() != nil || ctx.Err() != nil {
		return errors.New("confirmation_failed")
	}
	return nil
}

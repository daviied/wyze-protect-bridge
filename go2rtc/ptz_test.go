package wyze

import (
	"bytes"
	"sync/atomic"
	"testing"
	"time"
)

func TestK110Commands(t *testing.T) {
	want := []byte{'H', 'L', 5, 0, 0xFA, 0x2A, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 5}
	if got := buildK11002(1, 2, 5); !bytes.Equal(got, want) {
		t.Fatalf("got % x", got)
	}
	want = []byte{'H', 'L', 5, 0, 0x0A, 0x2B, 7, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x39, 0x30, 0, 0, 90, 0x2C, 1}
	if got := buildK11018(90, 300, time.UnixMilli(5_000_012_345)); !bytes.Equal(got, want) {
		t.Fatalf("got % x", got)
	}
	if at, err := parsePosition(want); err != nil || at != "90 300" { // the answer of K11006 has the same form
		t.Fatal(at, err)
	}
	for _, bad := range []string{"", "x", "3 0", "1", "go 200 1", "go 1 400"} {
		if cmd, _, ask := parseLine(bad); cmd != nil || ask {
			t.Fatal(bad)
		}
	}
}

func TestK110StopIsNotLate(t *testing.T) {
	lines, sent, asks := make(chan string, 16), make(chan byte, 50), 0
	done := make(chan bool)
	go func() {
		runPTZ(lines, func(b []byte) { sent <- b[16] + b[17] }, func() { asks++ })
		done <- true
	}()
	lines <- "1 0"
	time.Sleep(30 * time.Millisecond)
	lines <- "0 0"
	time.Sleep(20 * time.Millisecond)
	if len(sent) != 2 {
		t.Fatal("the stop waits")
	}
	time.Sleep(600 * time.Millisecond)
	if len(sent) != 4 || asks != 1 { // the stop comes 3 times
		t.Fatal(len(sent), asks)
	}
	lines <- "0 0"
	lines <- "0 2" // a new move cancels the other stops
	time.Sleep(600 * time.Millisecond)
	if len(sent) != 6 {
		t.Fatal(len(sent))
	}
	close(lines)
	<-done
}

func TestK110Meter(t *testing.T) {
	before := 0.5
	run := func(arrival func(i int) float64, drop func(i int) bool) string {
		m, base, text := &meter{}, time.Now(), ""
		var ts, no, last uint32
		for i := 0; i < 1000; i++ { // 50 s, 20 pictures per second
			if drop(i) {
				continue
			}
			d := uint32(i) - last
			last, no = uint32(i), uint32(i)
			ts += d % 20 * 4500 // go2rtc does not count full seconds
			if s, ok := m.add(base.Add(time.Duration(arrival(i)*1e9)), ts, no, uint64(base.UnixMicro())+uint64(i)*50_000-uint64(before*1e6)); ok {
				text = s
			}
		}
		return text
	}
	never := func(int) bool { return false }
	if s := run(func(i int) float64 { return float64(i) / 20 }, never); s != "delay: 0.0 20 0.5" {
		t.Fatal("steady:", s)
	}
	if s := run(func(i int) float64 { return float64(i) / 20 * 1.1 }, never); s < "delay: 4.0" || s > "delay: 5.1" {
		t.Fatal("slower and slower:", s)
	}
	if s := run(func(i int) float64 { return float64(i) / 20 }, func(i int) bool { return i > 300 && i < 380 }); s != "delay: 0.0 20 0.5" {
		t.Fatal("lost pictures:", s)
	}
	if s := run(func(i int) float64 { // stops for 3 s, then all pictures come 3 s late
		if i > 300 {
			return float64(i)/20 + 3
		}
		return float64(i) / 20
	}, never); s != "delay: 3.0 20 3.5" {
		t.Fatal("late:", s)
	}
	before = 900 // a camera with a wrong clock
	if s := run(func(i int) float64 { return float64(i) / 20 }, never); s != "delay: 0.0 20 -1.0" {
		t.Fatal("clock:", s)
	}
}

func TestK110Speed(t *testing.T) {
	for line, want := range map[string]byte{"1 0": 5, "1 0 9": 9, "0 2 1": 1} {
		if cmd, _, _ := parseLine(line); cmd == nil || cmd[18] != want {
			t.Fatal(line, cmd)
		}
	}
	for _, bad := range []string{"1 0 0", "1 0 10"} {
		if cmd, _, _ := parseLine(bad); cmd != nil {
			t.Fatal(bad)
		}
	}
}

func TestK110Home(t *testing.T) {
	cmd, stop, ask := parseLine("home")
	if !bytes.Equal(cmd, []byte{'H', 'L', 5, 0, 0xFC, 0x2A, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3}) || stop || !ask {
		t.Fatalf("% x", cmd)
	}
}

func TestK110Track(t *testing.T) {
	for line, want := range map[string]byte{"track 1": 1, "track 2": 2} {
		cmd, again, _ := parseLine(line)
		if !bytes.Equal(cmd, []byte{'H', 'L', 5, 0, 0x0E, 0x2B, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, want}) || !again {
			t.Fatalf("% x", cmd)
		}
	}
	if cmd, _, _ := parseLine("track 3"); cmd != nil {
		t.Fatal("track 3")
	}
}

func TestK110Repeat(t *testing.T) {
	var turn, stop atomic.Int32
	repeat(func() error { turn.Add(1); return nil })
	time.Sleep(60 * time.Millisecond)
	repeat(func() error { stop.Add(1); return nil })
	time.Sleep(200 * time.Millisecond)
	if turn.Load() != 2 || stop.Load() != 3 {
		t.Fatal(turn.Load(), stop.Load())
	}
}

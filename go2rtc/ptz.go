package wyze

// Added by wyze-protect-bridge: pan/tilt for the Wyze cameras that use the local (TUTK) protocol, and a delay meter.
//
// Lines on stdin:
//	"<horizontal> <vertical> [speed 1-9]"   1 = left or up, 2 = right or down, 0 = no move. "0 0" stops the motor.
//	"go <vertical> <horizontal>"   move to this position
//	"track 1", "track 2"   the camera follows movement: on, off
//	"home"   move to the start position of the camera
//	"?"   tell the position
// Lines on stdout: "ptz: at <vertical> <horizontal>" and "delay: <seconds> <pictures per second> <seconds> <kbit/s>":
// how much later than at the start, and the full delay by the clock of the camera (-1 = not known).
//
// The commands K11000 to K11018 are known from docker-wyze-bridge. K11002 turns the motor of a Cam Pan v3 until it is at its
// limit or gets a stop, so a stop must never wait behind another command, and it is sent more than one time.

import (
	"bufio"
	"encoding/binary"
	"fmt"
	"math"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"github.com/AlexxIT/go2rtc/pkg/tutk"
)

const (
	KCmdRotary       = 11002
	KCmdReset        = 11004
	KCmdPosition     = 11006
	KCmdPositionResp = 11007
	KCmdGoTo         = 11018
	KCmdTrack        = 11022
)

var (
	ptzOnce   sync.Once
	ptzClient atomic.Pointer[Client]
	ptzCount  atomic.Uint32
	sameAgain = []time.Duration{40 * time.Millisecond, 70 * time.Millisecond}
	ptzAsk    = make(chan struct{}, 1)
	stopAgain = []time.Duration{120 * time.Millisecond, 300 * time.Millisecond}
)

func buildHL(cmd uint16, payload ...byte) []byte {
	b := make([]byte, 16, 16+len(payload))
	copy(b, "HL")                                              // magic
	b[2] = 5                                                   // version
	binary.LittleEndian.PutUint16(b[4:], cmd)                  //
	binary.LittleEndian.PutUint16(b[6:], uint16(len(payload))) // payload len
	return append(b, payload...)
}

func buildK11002(horizontal, vertical, speed byte) []byte {
	return buildHL(KCmdRotary, horizontal, vertical, speed)
}

func buildK11018(vertical byte, horizontal uint16, now time.Time) []byte {
	p := binary.LittleEndian.AppendUint32(nil, uint32(now.UnixMilli()%1_000_000_000))
	return buildHL(KCmdGoTo, binary.LittleEndian.AppendUint16(append(p, vertical), horizontal)...)
}

// parseLine returns the command for the camera, or nil. ask: the line only asks for the position.
func parseLine(line string) (cmd []byte, stop, ask bool) {
	var h, v byte
	speed := byte(5)
	var pan uint16
	if line == "?" {
		return nil, false, true
	}
	if line == "track 1" || line == "track 2" {
		return buildHL(KCmdTrack, line[6]-'0'), true, false // "stop": send it again, UDP can lose it
	}
	if line == "home" {
		return buildHL(KCmdReset, 3), false, true
	}
	if n, _ := fmt.Sscanf(line, "go %d %d", &v, &pan); n == 2 && v <= 180 && pan < 360 {
		return buildK11018(v, pan, time.Now()), false, true
	}
	if n, _ := fmt.Sscan(line, &h, &v, &speed); n < 2 || h > 2 || v > 2 || speed < 1 || speed > 9 {
		return nil, false, false
	}
	return buildK11002(h, v, speed), h == 0 && v == 0, h == 0 && v == 0
}

// runPTZ sends each command at once and does not wait for an answer.
func runPTZ(lines <-chan string, send func([]byte), ask func()) {
	line, ok := <-lines
	for ok {
		cmd, stop, where := parseLine(line)
		if cmd != nil {
			send(cmd)
		}
		if where {
			ask()
		}
		again := stopAgain
		if !stop {
			again = nil
		}
		for next := false; !next; {
			var timer <-chan time.Time
			if len(again) > 0 {
				timer = time.After(again[0])
			}
			select {
			case line, ok = <-lines:
				next = true
			case <-timer: // UDP can lose the stop
				send(cmd)
				again = again[1:]
			}
		}
	}
}

// takePTZ makes this client the receiver of the commands.
func (c *Client) takePTZ() {
	ptzClient.Store(c)
	ptzOnce.Do(func() {
		lines := make(chan string, 16)
		go func() {
			for s := bufio.NewScanner(os.Stdin); s.Scan(); {
				lines <- s.Text()
			}
			close(lines)
		}()
		go runPTZ(lines, func(b []byte) {
			conn := ptzClient.Load().conn
			frame := conn.IOCtrlFrame(b)
			repeat(func() error { return conn.WriteFrame(frame) })
		}, func() {
			select {
			case ptzAsk <- struct{}{}:
			default:
			}
		})
		go func() {
			for range ptzAsk {
				tellPosition()
			}
		}()
	})
}

// repeat sends a command, and two times more if no newer command comes. An old "turn" must not come after a "stop".
func repeat(write func() error) {
	n := ptzCount.Add(1)
	if err := write(); err != nil {
		fmt.Println("ptz: not sent:", err)
		return
	}
	go func() {
		for _, wait := range sameAgain {
			time.Sleep(wait)
			if ptzCount.Load() != n {
				return
			}
			_ = write()
		}
	}()
}

// tellPosition reads the position until the motor stands still.
func tellPosition() {
	last := ""
	for i := 0; i < 30; i++ {
		at, err := ptzClient.Load().position()
		if err != nil {
			at, err = ptzClient.Load().position()
		}
		if err != nil {
			fmt.Println("ptz: no position:", err)
			return
		}
		if at == last && i > 2 { // the motor can need some time to start
			return
		}
		fmt.Println("ptz: at", at)
		last = at
		time.Sleep(600 * time.Millisecond)
	}
}

func (c *Client) position() (string, error) {
	req := buildHL(KCmdPosition, binary.LittleEndian.AppendUint32(nil, uint32(time.Now().Unix()))...)
	res, err := c.conn.WriteAndWaitIOCtrl(req, c.matchHL(KCmdPositionResp), 2*time.Second)
	if err != nil {
		return "", err
	}
	return parsePosition(c.extractHL(res))
}

func parsePosition(hl []byte) (string, error) {
	if len(hl) < 16+7 {
		return "", fmt.Errorf("short answer")
	}
	return fmt.Sprintf("%d %d", hl[20], binary.LittleEndian.Uint16(hl[21:])), nil
}

// meter compares the clock of the camera with the clock here. If pictures come later and later, a queue grows on the way.
type meter struct {
	size       int // bytes since the last message
	last, told time.Time
	ts, no     uint32
	n          int
	late, best float64 // seconds
	real       float64 // sum of the delays by the clock of the camera
	from, to   uint64  // time stamps of the first and last picture
}

func (m *meter) add(now time.Time, ts, no uint32, stamp uint64) (string, bool) {
	if m.last.IsZero() {
		m.last, m.told, m.ts, m.no = now, now, ts, no
		return "", false
	}
	dt := now.Sub(m.last).Seconds()
	diff := dt - float64(ts-m.ts)/90000
	if no != m.no+1 && diff > 0.5 {
		diff -= math.Round(diff) // pictures are lost, and the time stamps do not count full seconds
	}
	m.late += diff
	m.best = math.Min(m.best+dt*0.0002, m.late) // two clocks never have the same speed
	m.last, m.ts, m.no, m.n = now, ts, no, m.n+1
	if m.n == 1 {
		m.from, m.real = stamp, 0
	}
	m.to = stamp
	m.real += float64(now.UnixMicro()-int64(stamp)) / 1e6
	if s := now.Sub(m.told).Seconds(); s >= 10 {
		real := m.real / float64(m.n)
		if real < -2 || real > 60 || m.to < m.from+5_000_000 { // the clock of the camera is wrong, or this is not a clock
			real = -1
		}
		text := fmt.Sprintf("delay: %.1f %.0f %.1f", m.late-m.best, float64(m.n)/s, math.Max(real, -1))
		m.told, m.n = now, 0
		return text, true
	}
	return "", false
}

func (m *meter) watch(p *tutk.Packet) {
	if p.Channel == tutk.ChannelAudio {
		return
	}
	m.size += len(p.Payload)
	told := m.told
	if text, ok := m.add(time.Now(), p.Timestamp, p.FrameNo, tutk.VideoStamp.Load()); ok {
		fmt.Println(text, int(float64(m.size)/125/time.Since(told).Seconds()))
		m.size = 0
	}
}

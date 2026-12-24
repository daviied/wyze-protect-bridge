package dtls

// Added by wyze-protect-bridge: find Wyze cameras in another network.
//
// With WYZE_FIND=1, the program only searches. It reads {"hosts": [...], "cams": [{"uid", "enr", "mac"}]} from stdin and writes
// {"<mac>": "<address>"}. Broadcast does not go through a router, so each address gets the search message.

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"sync"
	"time"

	"github.com/AlexxIT/go2rtc/pkg/tutk"
)

type findCam struct{ UID, Enr, Mac string }

func init() {
	if os.Getenv("WYZE_FIND") != "1" {
		return
	}
	var in struct {
		Hosts []string
		Cams  []findCam
	}
	if err := json.NewDecoder(os.Stdin).Decode(&in); err != nil {
		fmt.Fprintln(os.Stderr, "bad input")
		os.Exit(1)
	}
	_ = json.NewEncoder(os.Stdout).Encode(find(in.Hosts, in.Cams, 32761, portCC51))
	os.Exit(0)
}

func find(hosts []string, cams []findCam, port, port2 int) map[string]string {
	var mu sync.Mutex
	var wg sync.WaitGroup
	got, times := map[string]string{}, map[string]int{}
	for _, cam := range cams {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if ip := findOne(hosts, cam, port, port2); ip != "" {
				mu.Lock()
				got[cam.Mac] = ip
				times[ip]++
				mu.Unlock()
			}
		}()
	}
	wg.Wait()
	for mac, ip := range got {
		if times[ip] > 1 { // it answers to each name, so it is not known which camera it is
			delete(got, mac)
		}
	}
	return got
}

// findOne uses its own socket, so each answer belongs to this camera.
func findOne(hosts []string, cam findCam, port, port2 int) string {
	conn, err := net.ListenUDP("udp4", nil)
	if err != nil {
		return ""
	}
	defer conn.Close()
	c := &DTLSConn{uid: cam.UID, authKey: string(CalculateAuthKey(cam.Enr, cam.Mac)), sid: tutk.GenSessionID()}
	one, two := tutk.TransCodeBlob(c.msgDisco(1)), c.msgDiscoCC51(0, 0, false)
	known := map[string]bool{}
	for _, h := range hosts {
		known[h] = true
	}
	found := make(chan string, 1)
	go func() {
		buf := make([]byte, 2048)
		for {
			n, from, err := conn.ReadFromUDP(buf)
			if err != nil {
				close(found)
				return
			}
			if known[from.IP.String()] && isDiscoAnswer(buf[:n]) {
				found <- from.IP.String()
				return
			}
		}
	}()
	pace := time.NewTicker(3 * time.Millisecond)
	defer pace.Stop()
	for round := 0; round < 3; round++ {
		for _, h := range hosts {
			ip := net.ParseIP(h)
			_, _ = conn.WriteToUDP(one, &net.UDPAddr{IP: ip, Port: port})
			_, _ = conn.WriteToUDP(two, &net.UDPAddr{IP: ip, Port: port})
			_, _ = conn.WriteToUDP(two, &net.UDPAddr{IP: ip, Port: port2})
			select {
			case ip := <-found:
				return ip
			case <-pace.C:
			}
		}
		_ = conn.SetReadDeadline(time.Now().Add(20 * time.Second))
		select {
		case ip := <-found:
			return ip
		case <-time.After(700 * time.Millisecond):
		}
	}
	return ""
}

func isDiscoAnswer(b []byte) bool {
	if len(b) >= packetSizeCC51 && string(b[:2]) == magicCC51 {
		return binary.LittleEndian.Uint16(b[4:]) == cmdDiscoCC51
	}
	data := tutk.ReverseTransCodeBlob(b)
	return len(data) >= 16 && binary.LittleEndian.Uint16(data[8:]) == cmdDiscoRes
}

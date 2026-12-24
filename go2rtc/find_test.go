package dtls

import (
	"encoding/binary"
	"net"
	"testing"

	"github.com/AlexxIT/go2rtc/pkg/tutk"
)

// camera answers like a camera of the older protocol, but only to its own name.
// port 0 = a free one, because two builds can run at the same time.
func camera(t *testing.T, ip string, port int, uid string, all bool) int {
	conn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP(ip), Port: port})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { conn.Close() })
	go func() {
		buf := make([]byte, 2048)
		for {
			n, from, err := conn.ReadFromUDP(buf)
			if err != nil {
				return
			}
			d := tutk.ReverseTransCodeBlob(buf[:n])
			if len(d) < discoSize || binary.LittleEndian.Uint16(d[8:]) != cmdDiscoReq || !all && string(d[headerSize:headerSize+20]) != uid {
				conn.WriteToUDP([]byte("noise"), from)
				continue
			}
			binary.LittleEndian.PutUint16(d[8:], cmdDiscoRes)
			conn.WriteToUDP(tutk.TransCodeBlob(d), from)
		}
	}()
	return conn.LocalAddr().(*net.UDPAddr).Port
}

func TestK110Find(t *testing.T) {
	a, b, c := "AAAAAAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBBBBBB", "CCCCCCCCCCCCCCCCCCCC"
	port := camera(t, "127.0.0.21", 0, a, false)
	camera(t, "127.0.0.23", port, b, false)
	hosts := []string{"127.0.0.20", "127.0.0.21", "127.0.0.22", "127.0.0.23"}
	cams := []findCam{{a, "k", "MA"}, {b, "k", "MB"}, {c, "k", "MC"}}
	if got := find(hosts, cams, port, port+1); len(got) != 2 || got["MA"] != "127.0.0.21" || got["MB"] != "127.0.0.23" {
		t.Fatal(got)
	}
	camera(t, "127.0.0.24", port, "", true)
	if got := find([]string{"127.0.0.24"}, cams, port, port+1); len(got) != 0 {
		t.Fatal(got)
	}
}

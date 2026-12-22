package wyze

// Added by wyze-protect-bridge: pan/tilt for the Wyze cameras that use the local (TUTK) protocol.
// Each line on stdin is "<horizontal> <vertical>": 1 = left or up, 2 = right or down, 0 = no move.
// Command K11002 comes from docker-wyze-bridge.

import (
	"bufio"
	"encoding/binary"
	"fmt"
	"os"
	"sync"
	"sync/atomic"
	"time"
)

const (
	KCmdRotary     = 11002
	KCmdRotaryResp = 11003
)

var (
	ptzOnce   sync.Once
	ptzClient atomic.Pointer[Client]
)

func buildK11002(horizontal, vertical byte) []byte {
	b := make([]byte, 19)
	copy(b, "HL")                                    // magic
	b[2] = 5                                         // version
	binary.LittleEndian.PutUint16(b[4:], KCmdRotary) // 11002
	binary.LittleEndian.PutUint16(b[6:], 3)          // payload len
	b[16], b[17], b[18] = horizontal, vertical, 5    // 5 = speed
	return b
}

// takePTZ makes this client the receiver of the commands.
func (c *Client) takePTZ() {
	ptzClient.Store(c)
	ptzOnce.Do(func() { go readPTZ() })
}

func readPTZ() {
	for lines := bufio.NewScanner(os.Stdin); lines.Scan(); {
		var h, v byte
		if n, _ := fmt.Sscan(lines.Text(), &h, &v); n != 2 || h > 2 || v > 2 {
			continue
		}
		c := ptzClient.Load()
		if _, err := c.conn.WriteAndWaitIOCtrl(buildK11002(h, v), c.matchHL(KCmdRotaryResp), 2*time.Second); err != nil {
			fmt.Println("ptz: no answer from the camera:", err)
		} else {
			fmt.Println("ptz: the camera answered")
		}
	}
}

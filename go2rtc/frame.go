package dtls

import "io"

// Added by wyze-protect-bridge. Each command has a number. If UDP loses a command, the camera can wait for that number and ignore
// all later commands. So the same frame must go out again, with the same number.

// IOCtrlFrame makes a command with the next number.
func (c *DTLSConn) IOCtrlFrame(payload []byte) []byte {
	return c.msgIOCtrl(payload)
}

// WriteFrame sends a frame from IOCtrlFrame.
func (c *DTLSConn) WriteFrame(frame []byte) error {
	conn := c.getClientConn()
	if conn == nil {
		return io.ErrClosedPipe
	}
	_, err := conn.Write(frame)
	return err
}

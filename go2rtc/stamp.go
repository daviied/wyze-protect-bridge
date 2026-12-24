package tutk

import "sync/atomic"

// VideoStamp is the time that the camera put in its last picture, in microseconds. Added by wyze-protect-bridge.
var VideoStamp atomic.Uint64

package wyze

import (
	"bytes"
	"testing"
)

func TestK11002(t *testing.T) {
	want := []byte{'H', 'L', 5, 0, 0xFA, 0x2A, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 5}
	if got := buildK11002(1, 2); !bytes.Equal(got, want) {
		t.Fatalf("got % x", got)
	}
}

#!/bin/sh
# Builds go2rtc 1.11.0 with pan/tilt and a delay meter for Wyze cameras. Use: build.sh <output file>. Needs git and Go.
set -eu
here=$(cd "$(dirname "$0")" && pwd); out=$1; src=$(mktemp -d)
git clone -q --depth 1 --branch v1.11.0 https://github.com/AlexxIT/go2rtc "$src"
test "$(git -C "$src" rev-parse HEAD)" = 085d6ab6dbccc86b41f6416ff6dd072ed557ca72
cp "$here"/ptz*.go "$src/pkg/wyze/"
cd "$src"
# the last line of Dial(): the camera accepted the login
sed -i '/^func Dial/,/^}/ s/^\treturn c, nil$/\tc.takePTZ()\n\treturn c, nil/' pkg/wyze/client.go
test "$(grep -c 'c.takePTZ()' pkg/wyze/client.go)" = 1
sed -i 's/^func (p \*Producer) Start() error {$/&\n\tvar late meter/; s/^\t\tvar name string$/\t\tlate.watch(pkt)\n&/' pkg/wyze/producer.go
test "$(grep -c 'late.watch(pkt)\|var late meter' pkg/wyze/producer.go)" = 2
env -u GOOS -u GOARCH go test ./pkg/wyze/ -run K110
CGO_ENABLED=0 go build -ldflags "-s -w" -trimpath -o "$out" .
rm -rf "$src"

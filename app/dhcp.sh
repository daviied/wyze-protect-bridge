#!/bin/sh
# Called by udhcpc. app/net.py reads this line and sets the address itself.
echo "LEASE $1 ${ip:--} ${router:--}"

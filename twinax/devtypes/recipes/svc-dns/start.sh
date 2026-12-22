#!/bin/sh
# Starts the service from the files the device was given (its day-0 files), then hands the console a shell.
# "ready" is said only once the service has started (it returned without an error), never after a delay.
mkdir -p /etc/dnsmasq.d
dnsmasq --conf-dir=/etc/dnsmasq.d,*.conf --log-facility=-
if [ $? -eq 0 ]; then echo "twinax service ready: dns"; else echo "twinax service failed: dns (see the lines above)"; fi
exec /bin/sh -l

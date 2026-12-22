#!/bin/sh
# Starts the service from the files the device was given (its day-0 files), then hands the console a shell.
# "ready" is said only once the service has started (it returned without an error), never after a delay.
radiusd -C >/dev/null 2>&1 || radiusd -XC | tail -5
radiusd
if [ $? -eq 0 ]; then echo "twinax service ready: radius"; else echo "twinax service failed: radius (see the lines above)"; fi
exec /bin/sh -l

#!/bin/sh
# Starts the service from the files the device was given (its day-0 files), then hands the console a shell.
# "ready" is said only once the service has started (it returned without an error), never after a delay.
touch /var/log/lab.log
rsyslogd -N1 -f /etc/rsyslog.conf >/dev/null 2>&1 || rsyslogd -N1 -f /etc/rsyslog.conf
rsyslogd -f /etc/rsyslog.conf
if [ $? -eq 0 ]; then echo "twinax service ready: syslog"; else echo "twinax service failed: syslog (see the lines above)"; fi
exec /bin/sh -l

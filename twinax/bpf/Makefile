# Compiled here (server-1 has no clang); the .o files are committed and shipped by install.sh.
# twinax_cable.o = the cable as before; twinax_cable_count.o = with per-tap counters and the drop flag (engine step 6).
# -ffile-prefix-map: the debug info names the source as ./twinax_cable.bpf.c, never this machine's folder (audit LG-22).
MAP = '-ffile-prefix-map=$(CURDIR)=.'
all: twinax_cable.o twinax_cable_count.o

twinax_cable.o: twinax_cable.bpf.c
	clang -O2 -g $(MAP) -target bpf -c twinax_cable.bpf.c -o twinax_cable.o

twinax_cable_count.o: twinax_cable.bpf.c
	clang -O2 -g $(MAP) -target bpf -DTWINAX_COUNT -c twinax_cable.bpf.c -o twinax_cable_count.o

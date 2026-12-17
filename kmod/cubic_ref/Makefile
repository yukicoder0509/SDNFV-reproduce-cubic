# Unmodified tcp_cubic.c of the running kernel, registered as "cubic_ref" so it can
# be loaded with module parameters. The built-in cubic computes beta_scale (the
# TCP-friendly slope) once at boot, so a runtime beta change does not fully apply.
#   make            build tcp_cubic_ref.ko
#   make load BETA=819 HYSTART=0
#   make unload
KDIR    ?= /lib/modules/$(shell uname -r)/build
UPSTREAM = ../upstream/tcp_cubic.c
BETA    ?= 819
HYSTART ?= 0

obj-m := tcp_cubic_ref.o

all: tcp_cubic_ref.c
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules

# The only change from upstream: the registered name.
tcp_cubic_ref.c: $(UPSTREAM)
	sed 's/\.name\t\t= "cubic",/.name\t\t= "cubic_ref",/' $< > $@
	grep -q '"cubic_ref"' $@

load: all
	-sudo rmmod tcp_cubic_ref 2>/dev/null
	sudo insmod tcp_cubic_ref.ko beta=$(BETA) hystart=$(HYSTART)

unload:
	sudo rmmod tcp_cubic_ref

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean
	rm -f tcp_cubic_ref.c

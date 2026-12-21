# CUBIC with an adaptive C (tcp_cubic_ac.c), registered as "cubic_ac".
# It starts from ../upstream/tcp_cubic.c; every change is marked "cubic_ac:".
# See them with:  diff -u ../upstream/tcp_cubic.c tcp_cubic_ac.c
#   make                                    build tcp_cubic_ac.ko
#   make load BETA=819 HYSTART=0 C_FIXED=0  C_FIXED=0 adapts C; 410 pins C = 0.4
#   make unload
KDIR    ?= /lib/modules/$(shell uname -r)/build
BETA    ?= 819
HYSTART ?= 0
C_FIXED ?= 0

obj-m := tcp_cubic_ac.o

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules

load: all
	-sudo rmmod tcp_cubic_ac 2>/dev/null
	sudo insmod tcp_cubic_ac.ko beta=$(BETA) hystart=$(HYSTART) c_fixed=$(C_FIXED)

unload:
	sudo rmmod tcp_cubic_ac

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean

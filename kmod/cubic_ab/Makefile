# CUBIC with an adaptive beta (tcp_cubic_ab.c), registered as "cubic_ab".
# It starts from ../upstream/tcp_cubic.c; every change is marked "cubic_ab:".
# See them with:  diff -u ../upstream/tcp_cubic.c tcp_cubic_ab.c
#   make                                       build tcp_cubic_ab.ko
#   make load BETA=819 HYSTART=0 BETA_FIXED=0  BETA_FIXED=0 adapts beta; 819 pins it to 0.2
#   DMIN_US=82000 or DMIN_EPOCH=1 changes the RTT that stands for an empty queue
#   make unload
KDIR       ?= /lib/modules/$(shell uname -r)/build
BETA       ?= 819
HYSTART    ?= 0
BETA_FIXED ?= 0
DMIN_US    ?= 0
DMIN_EPOCH ?= 0

obj-m := tcp_cubic_ab.o

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules

load: all
	-sudo rmmod tcp_cubic_ab 2>/dev/null
	sudo insmod tcp_cubic_ab.ko beta=$(BETA) hystart=$(HYSTART) beta_fixed=$(BETA_FIXED) \
	    dmin_us=$(DMIN_US) dmin_epoch=$(DMIN_EPOCH)

unload:
	sudo rmmod tcp_cubic_ab

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean

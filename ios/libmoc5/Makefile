CC ?= cc
CFLAGS ?= -O2 -std=gnu99 -Wall
moc5cli: libmoc5.c moc5cli.c moc5_lit.c moc5_tab.c ../moc5.h
	$(CC) $(CFLAGS) -I.. -I. -o $@ libmoc5.c moc5cli.c -lz -lm
test: moc5cli
	python3 test_libmoc5.py ./moc5cli
clean:
	rm -f moc5cli

/* moc5cli: c|d|c0|c1|c2 in out -- test driver for libmoc5. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "moc5.h"
int main(int argc, char **argv)
{
    FILE *f; uint8_t *in, *out; size_t n, on; int rc;
    if (argc != 4) { fprintf(stderr, "usage: moc5cli c0|c1|c2|d in out\n"); return 2; }
    f = fopen(argv[2], "rb"); if (!f) return 2;
    fseek(f, 0, SEEK_END); n = (size_t)ftell(f); fseek(f, 0, SEEK_SET);
    in = malloc(n ? n : 1); if (fread(in, 1, n, f) != n) return 2; fclose(f);
    rc = argv[1][0] == 'd' ? moc5_decompress(in, n, &out, &on)
                           : moc5_compress(in, n, argv[1][1] - '0', &out, &on);
    if (rc) { fprintf(stderr, "error %d\n", rc); return 1; }
    f = fopen(argv[3], "wb"); fwrite(out, 1, on, f); fclose(f);
    return 0;
}

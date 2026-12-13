/* Public C API for the iPad app (libmoc5). STATUS: header only, not implemented yet. */
#ifndef MOC5_H
#define MOC5_H
#include <stddef.h>
#include <stdint.h>
/* effort: 0 fast, 1 balanced, 2 best. Returns 0 on success; *out is malloc'd, free with moc5_buf_free. */
int  moc5_compress(const uint8_t *in, size_t n, int effort, uint8_t **out, size_t *out_n);
int  moc5_decompress(const uint8_t *in, size_t n, uint8_t **out, size_t *out_n);
void moc5_buf_free(uint8_t *p);
#endif

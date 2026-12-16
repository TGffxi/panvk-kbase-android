/* The exact header copied into Mesa, not a Python reimplementation. */
#include "mt6985_memory_policy.h"
#include <assert.h>
#include <stdio.h>
int main(void)
{
   uint32_t stride = 0;
   uint64_t span = 0;
   assert(!mt6985_tls_layout(0, 1024, 11, &stride, &span));
   assert(!mt6985_tls_layout(16, 0, 11, &stride, &span));
   assert(!mt6985_tls_layout(16, 1024, 65, &stride, &span));
   assert(!mt6985_tls_layout(UINT32_MAX, 1, 1, &stride, &span));
   assert(!mt6985_tls_layout(0x80000000u, UINT32_MAX, 64, &stride, &span));
   for (uint32_t n = 1; n <= 8192; ++n) {
      assert(mt6985_tls_layout(n, 1024, 21, &stride, &span));
      assert(stride >= n && stride >= 16 && !(stride & (stride-1)));
      assert(span == (uint64_t)stride * 1024 * 21);
   }
#if SIZE_MAX > UINT32_MAX
   assert(mt6985_tls_layout(65536, 4096, 32, &stride, &span));
   assert(span == UINT64_C(8589934592));
#endif
   uint32_t small = 0;
   for (unsigned i=0; i<127; ++i)
      assert(!mt6985_tls_should_shrink(4096, 1024, &small));
   assert(mt6985_tls_should_shrink(4096, 1024, &small));
   assert(!mt6985_tls_should_shrink(4096, 2048, &small) && small == 0);
   for (unsigned i=0; i<10000; ++i) {
      assert(!mt6985_tls_should_shrink(4096, 512, &small));
      assert(!mt6985_tls_should_shrink(4096, 4096, &small));
   }
   struct mt6985_pool_history h = {0};
   assert(mt6985_pool_keep(&h, 0, 80) == 100);
   mt6985_pool_next_reset(&h);
   for (unsigned i=1; i<128; ++i) {
      assert(mt6985_pool_keep(&h, 0, 4) == 100);
      mt6985_pool_next_reset(&h);
   }
   assert(mt6985_pool_keep(&h, 0, 4) == 6);
   assert(mt6985_pool_keep(&h, 4, 0) == 0);
   assert(mt6985_pool_keep(&h, 4, 3) == 3);
   assert(mt6985_pool_keep(&h, 4, UINT32_MAX) == UINT32_MAX);
   puts("MT6985 memory policy C tests: PASS");
   return 0;
}

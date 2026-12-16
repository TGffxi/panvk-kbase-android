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
   uint32_t off = 0, bytes = 0;
   assert(mt6985_pool_place(63, 128, 64, 4096, &off) && off == 64);
   assert(!mt6985_pool_place(UINT32_MAX-31, 16, 64, UINT64_MAX, &off));
   assert(!mt6985_pool_place(16, UINT64_MAX, 16, UINT64_MAX, &off));
   assert(!mt6985_pool_place(32, 32, 16, 63, &off));
   assert(!mt6985_pool_place(0, 16, 0, 4096, &off));
   assert(!mt6985_pool_place(0, 16, 3, 4096, &off));
   assert(mt6985_wls_instances(65535,65535,65535,1024)==1024);
   assert(mt6985_wls_instances(1,1,1,1024)==1);
   assert(mt6985_wls_instances(3,5,7,1024)==256);
   assert(mt6985_wls_instances(0,5,7,1024)==1);
   assert(mt6985_wls_instances(UINT32_MAX,UINT32_MAX,UINT32_MAX,1024)==1024);
   assert(mt6985_wls_span(129, 16, 21, &bytes) && bytes==86016);
   assert(!mt6985_wls_span(65536, 65536, 21, &bytes));
   assert(!mt6985_wls_span(128, 0, 21, &bytes));
   for (uint32_t x=1; x<65; ++x)
      for (uint32_t y=1; y<65; ++y) {
         uint32_t a=1,b=1;
         while(a<x) a*=2;
         while(b<y) b*=2;
         uint32_t expected=a*b>1024?1024:a*b;
         assert(mt6985_wls_instances(x,y,1,1024)==expected);
      }
   uint64_t desc = 0;
   assert(mt6985_desc_add(&desc, 6, 100, 32) && desc==600);
   assert(!mt6985_desc_add(&desc, 6, UINT32_MAX, 32));
   assert(desc==600);
   assert(mt6985_desc_add(&desc, 1, UINT32_MAX/32-600,32));
   assert(!mt6985_desc_add(&desc, 1, 1, 32));
   puts("MT6985 memory policy C tests: PASS");
   return 0;
}

/* The exact header copied into Mesa, not a Python reimplementation. */
#include "mt6985_memory_policy.h"
#include "mt6985_geometry_policy.h"
#include <assert.h>
#include <stdio.h>
/* Synthetic linear BC3 array. Three mip levels per layer, explicit padding.
 * Exercise both parent-relative and separately based shadow coordinates. */
static void test_bc_array_binding(void)
{
   const uint64_t bind = 12288, base = 0x100000, pitch = 768;
   const uint64_t mip[] = {0, 512, 704};
   const uint64_t row[] = {128, 64, 32};
   const unsigned rows[] = {4, 3, 2};
   for (unsigned layers = 1; layers <= 32; layers++) {
      const uint64_t raw = pitch * layers;
      const uint64_t start = (raw + 4095) & ~4095ULL;
      for (unsigned gfx = 0; gfx < 2; gfx++) {
         uint64_t total;
         assert(mt6985_bc_binding_extent(0, raw, gfx ? start : 0,
                                         gfx ? 0 : start, 4096 * layers, &total));
         assert(total == start + 4096 * layers);
         assert(mt6985_bound_range(base, bind + total, bind, total));
         assert(!mt6985_bound_range(base, bind + total - 1, bind, total));
         for (unsigned z = 0; z < layers; z++) {
            for (unsigned m = 0; m < 3; m++) {
               uint64_t addr, left;
               assert(mt6985_bc_plane_address(base + bind, 0, mip[m], raw,
                       z, pitch, rows[m] - 1, row[m], row[m]/16 - 1, 16,
                       &addr, &left));
               assert(addr + 16 == base + bind + z*pitch + mip[m] + rows[m]*row[m]);
               assert(left >= 16 && addr + left == base + bind + raw);
            }
         }
      }
   }
}

int main(void)
{
   test_bc_array_binding();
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
   assert(mt6985_draw_advance(UINT32_MAX-2, 8, UINT32_MAX)==UINT32_MAX);
   assert(mt6985_draw_advance(UINT32_MAX, 8, UINT32_MAX)==UINT32_MAX);
   assert(mt6985_draw_advance(100, 8, 103)==103);
   assert(mt6985_draw_advance(100, 8, 200)==108);
   assert(mt6985_fan_index(UINT64_C(4294967296), 7, 0)==7);
   assert(mt6985_fan_index(UINT32_MAX, 7, 3)==UINT64_C(4294967297));
   for (uint32_t end=1; end<257; ++end)
      for (uint32_t step=1; step<65; ++step) {
         uint32_t pos=0, loops=0;
         while (pos<end) {
            uint32_t next=mt6985_draw_advance(pos,step,end);
            assert(next>pos && next<=end);
            pos=next;
            ++loops;
         }
         assert(loops==(end+step-1)/step);
      }
   uint64_t row=0, slice=0, bc_span=0;
   uint32_t start=0, extent=0;
   assert(mt6985_bc_pitch(5,7,16,&row,&slice) && row==32 && slice==64);
   assert(mt6985_bc_pitch(1,1,8,&row,&slice) && row==8 && slice==8);
   assert(!mt6985_bc_pitch(UINT32_MAX,UINT32_MAX,16,&row,&slice));
   assert(!mt6985_bc_pitch(0,4,8,&row,&slice));
   assert(mt6985_bc_span(32,64,2,3,32,&bc_span) && bc_span==192);
   assert(!mt6985_bc_span(32,32,2,3,32,&bc_span));
   assert(!mt6985_bc_span(32,64,2,UINT32_MAX,32,&bc_span));
   assert(!mt6985_bc_span(UINT64_C(4294967296),64,1,1,32,&bc_span));
   assert(!mt6985_bc_span(32,64,2,1,36,&bc_span));
   assert(!mt6985_bc_span(0,0,1,1,8,&bc_span));
   assert(mt6985_bc_axis(4,8,7,&start,&extent) && start==4 && extent==3);
   assert(mt6985_bc_axis(3,UINT32_MAX,7,&start,&extent) && start==0 && extent==7);
   assert(!mt6985_bc_axis(-1,4,16,&start,&extent));
   assert(!mt6985_bc_axis(16,4,16,&start,&extent));
   for (uint32_t w=1;w<=128;++w)
      for (uint32_t h=1;h<=128;++h) {
         assert(mt6985_bc_pitch(w,h,16,&row,&slice));
         assert(mt6985_bc_span(row,slice,(h+3)/4,2,row,&bc_span));
         assert(bc_span==2*slice);
      }
   uint64_t addr=0, avail=0;
   assert(mt6985_bc_plane_address(0x10000,4096,4352,8192,
          1,1024,2,64,3,16,&addr,&avail));
   assert(addr==0x10000+4096+256+1024+128+48 && avail==8192-256-1024-128-48);
   assert(!mt6985_bc_plane_address(0x10000,4096,4095,8192,
          0,1024,0,64,0,16,&addr,&avail));
   assert(!mt6985_bc_plane_address(0x10000,4096,4096,8192,
          8,1024,0,64,0,16,&addr,&avail));
   assert(!mt6985_bc_plane_address(UINT64_MAX-8,16,16,8192,
          0,1024,0,64,0,16,&addr,&avail));
   assert(!mt6985_bc_plane_address(0x10000,0,0,8192,
          UINT32_MAX,UINT64_MAX,0,64,0,16,&addr,&avail));
   assert(mt6985_bc_plane_address(0x10000,4096,4096,8192,
          0,1024,0,64,511,16,&addr,&avail) && avail==16);
   uint64_t plane_end = 0;
   assert(mt6985_plane_end(4096,8192,&plane_end) && plane_end==12288);
   assert(!mt6985_plane_end(UINT64_MAX,1,&plane_end));
   assert(!mt6985_plane_end(0,0,&plane_end));
   assert(mt6985_bound_range(0x10000,16384,4096,12288));
   assert(!mt6985_bound_range(0x10000,16383,4096,12288));
   assert(!mt6985_bound_range(0x10000,16384,UINT64_MAX,1));
   assert(!mt6985_bound_range(UINT64_MAX-8,16384,8,2));
   assert(mt6985_bound_range(UINT64_MAX-8,16384,8,1));
   assert(!mt6985_bound_range(0,16384,0,1));
   for (uint64_t cap=1;cap<=64;++cap)
      for (uint64_t off=0;off<=65;++off)
         for (uint64_t len=0;len<=65;++len)
            assert(mt6985_bound_range(4096,cap,off,len)==
                   (len>0 && off+len<=cap));
   uint64_t cache_start=0, cache_end=0;
   assert(mt6985_cache_range(4096,63,2,64,&cache_start,&cache_end));
   assert(cache_start==0 && cache_end==128);
   assert(mt6985_cache_range(4097,4096,1,64,&cache_start,&cache_end));
   assert(cache_start==4096 && cache_end==4097);
   assert(mt6985_cache_range(UINT64_MAX,UINT64_MAX-8,8,64,&cache_start,&cache_end));
   assert(cache_end==UINT64_MAX && cache_start<=UINT64_MAX-8);
   assert(!mt6985_cache_range(4096,4095,2,64,&cache_start,&cache_end));
   assert(!mt6985_cache_range(4096,0,1,0,&cache_start,&cache_end));
   assert(!mt6985_cache_range(4096,0,1,48,&cache_start,&cache_end));
   for (uint64_t c=1;c<=128;++c)
      for (uint64_t o=0;o<c;++o) {
         assert(mt6985_cache_range(c,o,c-o,64,&cache_start,&cache_end));
         assert(cache_start<=o && cache_end==c && !(cache_start&63));
      }
   assert(mt6985_ring_room(128,64,256,192)==1);
   assert(mt6985_ring_room(128,64,256,193)==0);
   assert(mt6985_ring_room(128,129,256,64)==-1);
   assert(mt6985_ring_room(300,0,256,64)==-1);
   assert(mt6985_ring_room(UINT64_MAX-8,UINT64_MAX-8,256,16)==-1);
   assert(mt6985_ring_room(0,0,256,257)==-1);
   assert(mt6985_cs_extent(0x10000,64));
   assert(!mt6985_cs_extent(0,64));
   assert(!mt6985_cs_extent(0x10004,64));
   assert(!mt6985_cs_extent(0x10000,63));
   assert(!mt6985_cs_extent(UINT64_MAX-7,16));
   assert(mt6985_cs_extent(UINT64_MAX-7,8));
   for (uint64_t cap=8;cap<=128;cap+=8)
      for (uint64_t used=0;used<=cap;used+=8)
         for (uint64_t need=8;need<=cap;need+=8)
            assert(mt6985_ring_room(4096+used,4096,cap,need)==
                   (need<=cap-used));
   uint64_t bc_binding_total;
   /* The exact regression: nonempty raw plane, gfx shadow's first mip
    * starts at zero relative to the separately offset decoded plane. */
   assert(mt6985_bc_binding_extent(0,4096,4096,0,8192,&bc_binding_total));
   assert(bc_binding_total==12288);
   assert(mt6985_bound_range(0x10000,16384,4096,bc_binding_total));
   assert(!mt6985_bound_range(0x10000,16383,4096,bc_binding_total));
   /* Compute decoder: same allocation base, absolute mip offsets. */
   assert(mt6985_bc_binding_extent(0,4096,0,4096,8192,&bc_binding_total));
   assert(bc_binding_total==12288);
   assert(mt6985_bc_binding_extent(4096,4096,8192,4096,8192,&bc_binding_total));
   assert(bc_binding_total==20480);
   assert(!mt6985_bc_binding_extent(0,4096,4095,0,8192,&bc_binding_total));
   assert(!mt6985_bc_binding_extent(0,4096,UINT64_MAX,1,1,&bc_binding_total));
   assert(!mt6985_bc_binding_extent(0,4096,UINT64_MAX-8,0,9,&bc_binding_total));
   for (uint64_t raw=4096;raw<=65536;raw+=4096)
      for (uint64_t shadow=4096;shadow<=65536;shadow+=4096) {
         assert(mt6985_bc_binding_extent(0,raw,raw,0,shadow,&bc_binding_total));
         assert(bc_binding_total==raw+shadow);
         assert(mt6985_bc_binding_extent(0,raw,0,raw,shadow,&bc_binding_total));
         assert(bc_binding_total==raw+shadow);
      }
   uint64_t generation_span;
   assert(mt6985_tls_generation_span(256,12058624,4096,&generation_span));
   assert(generation_span==192937984);
   assert(mt6985_tls_generation_span(1024,48234496,4096,&generation_span));
   assert(generation_span==192937984);
   assert(!mt6985_tls_generation_span(4096,192937984,1024,&generation_span));
   assert(!mt6985_tls_generation_span(16,17,32,&generation_span));
   assert(!mt6985_tls_generation_span(1,UINT64_MAX,2,&generation_span));
   for (uint32_t w=16;w<=4096;w*=2)
      for (uint32_t a=w;a<=4096;a*=2)
         for (uint32_t slots=1;slots<=128;slots++)
            assert(mt6985_tls_generation_span(w,(uint64_t)w*slots,a,&generation_span) &&
                   generation_span==(uint64_t)a*slots);
   uint64_t retained=0;
   assert(mt6985_cache_keep_bytes(&retained,64ull*1024*1024,MT6985_BIG_CACHE_BUDGET));
   assert(mt6985_cache_keep_bytes(&retained,64ull*1024*1024,MT6985_BIG_CACHE_BUDGET));
   assert(!mt6985_cache_keep_bytes(&retained,1,MT6985_BIG_CACHE_BUDGET));
   assert(retained==MT6985_BIG_CACHE_BUDGET);
   assert(!mt6985_cache_keep_bytes(&retained,UINT64_MAX,MT6985_BIG_CACHE_BUDGET));
   assert(mt6985_pool_better_fit(4096,8192,16384));
   assert(!mt6985_pool_better_fit(4096,2048,16384));
   assert(!mt6985_pool_better_fit(4096,32768,16384));
   for (uint64_t budget=1;budget<=128;++budget)
      for (uint64_t used=0;used<=budget;++used)
         for (uint64_t bytes=1;bytes<=128;++bytes) {
            uint64_t kept=used;
            bool fits=bytes<=budget-used;
            assert(mt6985_cache_keep_bytes(&kept,bytes,budget)==fits);
            assert(kept==(fits?used+bytes:used));
         }

   assert(mt6985_va_contains(0x100000000ull, 4096, 0x100000fffull, 1));
   assert(!mt6985_va_contains(0x100000000ull, 4096, 0x100000fffull, 2));
   assert(!mt6985_va_contains(0x100000000ull, 4096, 0xfff, 1));
   assert(mt6985_va_contains(UINT64_MAX - 15, 16, UINT64_MAX, 1));
   assert(!mt6985_va_contains(UINT64_MAX - 15, 16, UINT64_MAX, 2));
   assert(!mt6985_va_contains(0x1000, 4096, 0x1000, 0));
   struct mt6985_va_history history = {0};
   struct mt6985_va_record record = {0};
   assert(!mt6985_va_recent(&history, 0x1000, &record));
   mt6985_va_retire(&history, UINT64_MAX, 2);
   assert(history.count == 0);
   for (uint64_t n=1; n<=MT6985_VA_HISTORY_COUNT+3; ++n)
      mt6985_va_retire(&history, n*4096, 4096);
   assert(history.count == MT6985_VA_HISTORY_COUNT);
   assert(!mt6985_va_recent(&history, 4096, &record));
   assert(mt6985_va_recent(&history, 4*4096+4095, &record));
   assert(record.base == 4*4096 && record.size == 4096);
   mt6985_va_retire(&history, 0x100000000ull, 8192);
   mt6985_va_retire(&history, 0x100000000ull, 4096);
   assert(mt6985_va_recent(&history, 0x100000010ull, &record));
   assert(record.size == 4096);
   for (uint64_t off=0; off<80; ++off)
      for (uint64_t bytes=0; bytes<80; ++bytes)
         assert(mt6985_va_contains(0x500000000ull,64,0x500000000ull+off,bytes)
                == (bytes && off < 64 && bytes <= 64-off));

   uint64_t sync_addr = 0;
   const uint64_t draw_va=0x100000000ull,tess_va=0x200000000ull,sync_va=0x300000000ull;
   assert(mt6985_prerast_sync_address(draw_va,draw_va,0,sync_va,128,0,64,16,16,&sync_addr));
   assert(sync_addr==sync_va);
   assert(mt6985_prerast_sync_address(tess_va,draw_va,tess_va,sync_va,128,0,64,16,16,&sync_addr));
   assert(sync_addr==sync_va+64);
   assert(!mt6985_prerast_sync_address(0,draw_va,0,sync_va,128,0,64,16,16,&sync_addr));
   assert(!mt6985_prerast_sync_address(draw_va,draw_va,draw_va,sync_va,128,0,64,16,16,&sync_addr));
   assert(!mt6985_prerast_sync_address(0x400000000ull,draw_va,tess_va,sync_va,128,0,64,16,16,&sync_addr));
   assert(!mt6985_prerast_sync_address(tess_va,draw_va,tess_va,sync_va,79,0,64,16,16,&sync_addr));
   assert(!mt6985_prerast_sync_address(tess_va,draw_va,tess_va,UINT64_MAX-64,128,0,64,16,16,&sync_addr));
   assert(!mt6985_prerast_sync_address(draw_va,draw_va,tess_va,0,128,0,64,16,16,&sync_addr));
   for (uint64_t cap=1;cap<=128;++cap)
      for (uint64_t off=0;off<=128;++off) {
         bool valid=off<=cap && 16<=cap-off;
         assert(mt6985_prerast_sync_address(tess_va,draw_va,tess_va,sync_va,cap,0,off,16,16,&sync_addr)==valid);
         if(valid) assert(sync_addr==sync_va+off);
      }

   assert(mt6985_cs_pending_report(76705,76715)==10);
   assert(mt6985_cs_pending_report(0,UINT64_MAX)==16);
   assert(mt6985_cs_pending_report(UINT64_MAX-2,UINT64_MAX)==2);
   assert(mt6985_cs_pending_report(UINT64_MAX,0)==0);
   assert(mt6985_cs_pending_report(42,42)==0);
   for (uint64_t done=0;done<128;++done)
      for (uint64_t emitted=0;emitted<128;++emitted) {
         uint64_t n=emitted>done?emitted-done:0;
         assert(mt6985_cs_pending_report(done,emitted)==(n>16?16:n));
      }
   for (uint64_t n=0;n<4096;++n)
      assert(mt6985_cs_history_index(n)==mt6985_cs_history_index(n+64));
   assert(mt6985_cs_history_index(UINT64_MAX)==63);

   assert(!mt6985_cs_wait_completed(76705,76715,false,1000,1000,0));
   assert(mt6985_cs_wait_completed(76715,76715,false,0,1000,1));
   assert(mt6985_cs_wait_completed(0,1,true,1000,1000,0));
   assert(!mt6985_cs_wait_completed(0,1,true,1000,1000,1));
   assert(!mt6985_cs_wait_completed(0,1,true,999,1000,0));
   for (uint64_t seq=0;seq<32;++seq)
      for (uint64_t target=0;target<32;++target)
         for (uint32_t active=0;active<2;++active)
            for (uint64_t extract=0;extract<4;++extract)
               for (uint64_t insert=0;insert<4;++insert) {
                  assert(mt6985_cs_wait_completed(seq,target,false,extract,insert,active)==(seq>=target));
                  assert(mt6985_cs_wait_completed(seq,target,true,extract,insert,active)==(seq>=target || (extract>=insert && !active)));
               }
   puts("MT6985 memory policy C tests: PASS");
   return 0;
}

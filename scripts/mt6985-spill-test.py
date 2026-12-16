#!/usr/bin/env python3
"""Compile the actual transformed patch-153 loop against deterministic spill stubs.
Run from the repo root after apply-patches and mt6985-wsi-trace --mesa.
This exercises selection control, not the allocator or GPU.
"""
import subprocess
from pathlib import Path
import tempfile
s = Path('work/mesa/src/panfrost/compiler/bifrost/bi_ra.c').read_text()
loop=s[s.index('unsigned spilled ='):s.index('free(benefit);')]
source = ('''
#include <assert.h>
#include <stdio.h>
#define MESA_SHADER_COMPUTE 5
#define mesa_logi(...) ((void)0)
#define BITSET_SET(b,n) ((b)[(n)] = 1)
#define bi_get_index(i) (i)
#define bi_choose_spill_node(l,b,v,i) ((int)(i))
#define bi_spill_register(c,n,o,p) ((o)+4)
static unsigned run(unsigned stage,unsigned iter_count,unsigned mask) {
  struct state {unsigned failed_count; int failed[8];} val={.failed_count=8}, *l=&val;
  struct shader {unsigned stage;} sh={stage},*ctx=&sh;
  unsigned max_iters=2000,spill_count=0,no_spill[8]={0};
  for(int n=0;n<8;n++) l->failed[n]=(mask&(1u<<n))?n:-1;
''' + loop + '''
  assert(spill_count==4*spilled);
  unsigned selected=0;
  for(unsigned n=0;n<8;n++) selected+=no_spill[n];
  assert(selected==spilled);
  return spilled;
}
int main(void) {
 unsigned passes[]={1,2,998,999,1000,1001,1999,2000};
 for(unsigned stage=0;stage<8;stage++)
 for(unsigned i=0;i<8;i++)
 for(unsigned mask=0;mask<256;mask++) {
    unsigned n=__builtin_popcount(mask);
    unsigned want=stage==5 && passes[i]<1000 && n ? 1 : n;
    assert(run(stage,passes[i],mask)==want);
 }
 puts("16384 compiler spill control cases PASS");
}
''')

with tempfile.TemporaryDirectory() as out:
    exe = str(Path(out) / 'spill-test')
    subprocess.run(['cc','-std=c11','-O2','-Wall','-Wextra','-Werror',
                    '-fsanitize=undefined','-fno-sanitize-recover=all',
                    '-x','c','-','-o',exe],input=source,text=True,check=True)
    subprocess.run([exe],check=True)

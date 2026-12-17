"""Exercise the actual generated meta helpers with a minimal CPU descriptor model."""
import os
from pathlib import Path
import subprocess
import tempfile

def run(meta, context):
    saved = context.split("struct mt6985_meta_saved {", 1)[1].split("};", 1)[0]
    start = meta.index("static void\nmt6985_meta_enter(")
    end = meta.index("\n}", meta.index("static void\nmt6985_meta_leave(", start)) + 2
    src = """
#include <stdbool.h>
#include <stddef.h>
#include <assert.h>
#include <string.h>
#include <stdio.h>
#define BITSET_SET(s,b) ((s) |= 1u << (b))
#define BITSET_CLEAR(s,b) ((s) &= ~(1u << (b)))
#define BITSET_TEST(s,b) ((s) & (1u << (b)))
struct panvk_descriptor_set { unsigned char bytes[192*32]; };
struct panvk_descriptor_state {
 const struct panvk_descriptor_set *sets[2];
 struct panvk_descriptor_set *push_sets[2], *mt_meta_spare;
 unsigned dirty_push_sets;
};
struct mt6985_meta_saved {
""" + saved + "};\n" + meta[start:end] + """
int main(void) {
 struct panvk_descriptor_set app, regular, internal, nested;
 unsigned cases = 0;
 for(unsigned slots=0;slots<=192;slots++)
 for(unsigned binding=0;binding<3;binding++)
 for(unsigned dirty=0;dirty<4;dirty++)
 for(unsigned spare=0;spare<2;spare++) {
   memset(&app,0x53,sizeof(app));
   struct panvk_descriptor_state state = {
      .sets={binding==0?NULL:binding==1?&regular:&app,&regular},
      .push_sets={&app,NULL},.dirty_push_sets=dirty,
      .mt_meta_spare=spare?&internal:NULL
   };
   const struct panvk_descriptor_set *orig = state.sets[0];
   struct mt6985_meta_saved a,b;
   mt6985_meta_enter(&state,&a);
   assert(!state.sets[0] && state.push_sets[0]==(spare?&internal:NULL));
   assert(state.dirty_push_sets==(dirty&2));
   state.sets[0]=state.push_sets[0]=&internal;
   memset(state.push_sets[0]->bytes,0xab,slots*32);
   state.dirty_push_sets|=1;
   mt6985_meta_enter(&state,&b);
   assert(!state.push_sets[0] && !state.sets[0]);
   state.sets[0]=state.push_sets[0]=&nested;
   mt6985_meta_leave(&state,&b);
   assert(state.sets[0]==&internal && state.push_sets[0]==&internal);
   assert(state.dirty_push_sets==(dirty|1));
   mt6985_meta_leave(&state,&a);
   assert(state.sets[0]==orig && state.push_sets[0]==&app);
   assert(state.dirty_push_sets==dirty && state.sets[1]==&regular);
   assert(state.mt_meta_spare==&internal);
   for(unsigned j=0;j<sizeof(app);j++) assert(app.bytes[j]==0x53);
   /* Meta pass without a push, including the allocation-failure path. */
   mt6985_meta_enter(&state,&a);
   assert(state.push_sets[0]==&internal);
   mt6985_meta_leave(&state,&a);
   assert(state.sets[0]==orig && state.push_sets[0]==&app);
   assert(state.dirty_push_sets==dirty && state.mt_meta_spare==&internal);
   cases++;
 }
 printf("MT6985 meta isolation: %u cases passed\\n",cases);
}
"""
    with tempfile.TemporaryDirectory() as td:
        binary = str(Path(td) / "meta-test")
        subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=" + os.getenv("MT6985_TEST_SAN", "undefined"),
                        "-fno-sanitize-recover=all", "-x", "c", "-", "-o", binary],
                       input=src, text=True, check=True)
        subprocess.run([binary], check=True)

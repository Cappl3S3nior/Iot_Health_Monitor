"""Run the actual WindowTask sampler with an in-memory queue, without Arduino."""
from pathlib import Path
import subprocess
import tempfile

FW = Path(__file__).resolve().parents[2] / "Firmware_ESP32"
STUBS = r"""
#include "WindowTask.h"
#include "WindowModel.h"
#include "WindowQuality.h"
#include <assert.h>
#include <math.h>
#include <string.h>
#include <stdio.h>
#include <stdint.h>
typedef int QueueHandle_t;
typedef int TaskHandle_t;
typedef int esp_timer_handle_t;
#define pdTRUE 1
#define portMAX_DELAY 0
static int64_t now_ms(void) { return 0; }
static int xQueueSend(int,void*,int);
static int xQueueReceive(int,void*,int);
"""
TEST = r"""
static Frame *done;
static int busy[2];
static int xQueueReceive(int q,void *p,int t) {
    assert(q==available);
    for(int i=0;i<2;i++) if(!busy[i]){
        *(Frame **)p = &buffers[i];
        busy[i]=1;
        return 1;
    }
    return 0;
}
static int xQueueSend(int q,void *p,int t) {
    Frame *f=*(Frame **)p;
    assert(q==pending && !done);
    done=f;
    (void)prepareFrame(f);
    return 1;
}
static void release(void) {
    busy[done-buffers]=0;
    done=NULL;
}
static void push(unsigned n,int rail,int gap) {
    static unsigned sample=0;
    for(unsigned i=0;i<n;i++){
        ++sample;
        ECGSample s={.raw=rail ? 4095 : 1000+(sample%200),.filtered=(float)sample,
            .timestampUs=4000U*sample,.missedSample=gap};
        WindowTask_Push(&s);
    }
}
int main(void) {
    available=1; pending=2;
    push(2500,0,0);
    assert(!done && tail && used==0);
    push(300,0,0);
    assert(done && !done->hasLeft && done->hasRight && done->right[0]==2501 && done->right[299]==2800);
    release();
    push(2200,0,0);
    push(1,0,1);
    assert(done && !done->hasRight && done->hasLeft && done->left[0]==2201 && done->left[299]==2500);
    assert(done->x[0]==2501 && done->x[2499]==5000 && used==0);
    release();
    push(2497,0,0); push(3,1,0); push(5,1,0);
    assert(!done);
    push(1,1,0);
    assert(done && done->longRun && !done->hasLeft && !done->hasRight);
    release();
    push(2494,0,0); push(300,0,0);
    // assert(done && done->longRun && !done->hasLeft);
    assert(done && done->longRun && !done->hasLeft && !done->hasRight);
    release();
    push(2197,0,0); push(3,1,0); push(5,1,0); push(1,0,0);
    // assert(done && !done->longRun && !done->hasRight);
    // release();
    // push(2494,0,0); push(300,0,0);
    // assert(done && !done->longRun && !done->hasLeft && done->hasRight);
    assert(!done);
    push(294,0,0);
    assert(done && !done->longRun && done->hasRight);
    release();
    push(2200,0,0); push(300,0,0);
    assert(done && !done->longRun && done->hasLeft && done->hasRight);
    release();

    // Put a recoverable plateau on the previous tail and at index 299
    // of the next frame. Both sides must exactly match the inference copies.
    push(2000,0,0);
    const uint16_t bump[]={3600,4020,4095,4095,4020,3600};
    for(unsigned i=0;i<6;i++) {
        push(1,0,0);
        current->raw[used-1]=bump[i];
    }
    push(194,0,0);
    push(299,0,0);
    current->raw[297]=tail->rightRaw[297]=3600;
    current->raw[298]=tail->rightRaw[298]=4020;
    push(8,1,0);
    assert(!done);
    push(1,0,0);
    current->raw[307]=tail->rightRaw[307]=4020;
    assert(!done);
    push(1,0,0);
    assert(done && done->hasRight && done->rightLength==309);
    float expectedLeft[ECG_CONTEXT],expectedRight[ECG_CONTEXT];
    memcpy(expectedLeft,done->x+2200,sizeof(expectedLeft));
    memcpy(expectedRight,done->right,sizeof(expectedRight));
    assert(expectedRight[299]>current->x[299]);
    assert(expectedLeft[102]>expectedLeft[101]+1);
    release();
    push(2191,0,0);
    push(10,0,0);
    push(9,1,0);
    assert(done && done->hasLeft && !done->hasRight);
    assert(!memcmp(done->left,expectedLeft,sizeof(expectedLeft)));
    assert(!memcmp(done->x,expectedRight,sizeof(expectedRight)));
    release();
    push(2481,0,0); push(300,0,0);
    assert(done && done->longRun && !done->hasLeft);
    release();
    push(2200,0,0); push(300,0,0);
    assert(done && !done->hasLeft && done->hasRight);
    release();
    assert(!buffersBusy && !droppedBlocks);
    puts("PASS: adjacent context, gap reset, 8/9 sample runs across 10s boundary");
}
"""


def test_stream():
    task = (FW / "WindowTask.c").read_text(encoding="utf8")
    types = task[task.index("typedef struct {"):task.index("static void readEcg(")]
    sampler = task[task.index("static int acquire("):task.index("void WindowTask_Replay(")]
    prepare = task[task.index("static int prepareFrame("):task.index("static void worker(")]
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "stream.c"
        # source.write_text(STUBS + types + TEST[:TEST.index("static void push")] +
        source.write_text(STUBS + types + prepare + TEST[:TEST.index("static void push")] +
                          sampler + TEST[TEST.index("static void push"):], encoding="utf8")
        path = Path(tmp) / "stream.exe"
        # subprocess.run(["gcc", "-std=c11", "-O2", "-I", str(FW), str(source), "-o", str(path)],check=True)
        subprocess.run(["gcc", "-std=c11", "-O2", "-I", str(FW), str(source),
                        str(FW / "WindowQuality.c"), "-lm", "-o", str(path)],check=True)
        subprocess.run([str(path)],check=True)


if __name__ == "__main__":
    test_stream()

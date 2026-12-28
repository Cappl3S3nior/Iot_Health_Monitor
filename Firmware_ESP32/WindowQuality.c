#include "WindowQuality.h"
#include "WindowModel.h"
#include <math.h>

// int ecg_correct_clipping(float *signal, const uint16_t *raw, int cross_limit) {
static int correct_segment(float *signal, const uint16_t *raw, int length, int cross_limit) {
    unsigned run = 0, total = 0;
    if (!signal || !raw || cross_limit) return -1;
    // for (int i=0; i<ECG_WINDOW; ++i) {
    for (int i=0; i<length; ++i) {
        if (!isfinite(signal[i]) || !raw[i] || raw[i]>4095) return -1;
        if (raw[i]==4095) {
            if (++run>ECG_MAX_CLIP_RUN || ++total>ECG_MAX_CLIPPED) return -1;
        } else run=0;
    }
    if (!total) return 0;
    // Same HP, LP and RBJ notch as ECG.cpp. Linearity lets us filter only
    // the estimated difference. Its state is local to this inference window.
    static const double sos[3][5] = {
        {.991153595101663,-1.982307190203326,.991153595101663,-1.9822289297925284,.9823854506141251},
        {.1453238838770424,.2906477677540848,.1453238838770424,-.6710290907740961,.2523246262822659},
        {.9843963899782295,-.6083904274092423,.9843963899782295,-.6083904274092423,.9687927799564593}
    };
    double s[3]={0},t[3]={0};
    int changed=0;
    // for (int i=0;i<ECG_WINDOW;) {
    for (int i=0;i<length;) {
        int j=i;
        // while (j<ECG_WINDOW && raw[j]==4095) ++j;
        while (j<length && raw[j]==4095) ++j;
        double a=0,b=0,curve=0;
        // if (j>i && i>=2 && j+1<ECG_WINDOW) {
        if (j>i && i>=2 && j+1<length) {
            a=raw[i-1]; b=raw[j];
            double up=a-raw[i-2],down=b-raw[j+1];
            if (up>0 && down>0) curve=(up+down)/(2*(j-i+2));
        }
        int width=j-i+1;
        if (j==i) ++j;
        for (int p=i;p<j;++p) {
            int u=p-i+1;
            double d=0;
            if (curve>0) {
                double estimate=a+(b-a)*u/width+curve*u*(width-u);
                d=fmin(512.,fmax(0.,estimate-4095.));
                changed+=d>0;
            }
            if (!changed) continue;
            for (int k=0;k<3;++k) {
                const double *c=sos[k];
                double y=c[0]*d+s[k];
                s[k]=c[1]*d-c[3]*y+t[k];
                t[k]=c[2]*d-c[4]*y;
                d=y;
            }
            signal[p]=(float)(signal[p]+d);
        }
        i=j;
    }
    return changed;
}

int ecg_correct_clipping(float *signal, const uint16_t *raw, int cross_limit) {
    return correct_segment(signal,raw,ECG_WINDOW,cross_limit);
}

int ecg_correct_prefix(float *signal, const uint16_t *raw, unsigned length) {
    if (length < ECG_CONTEXT || length > ECG_CONTEXT + ECG_CLIP_LOOKAHEAD) return -1;
    // The causal filter starts at the same index as the next inference copy.
    // A short plateau ending near index 299 also needs its two right shoulders.
    return correct_segment(signal,raw,(int)length,0);
}

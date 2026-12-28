#include "WindowModel.h"
#include "WindowWeights.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define N ECG_WINDOW
// #define K 50
#define K 64
#define SPAN (N+2*ECG_CONTEXT)
static int span, origin, featureBeats;
#define PAD 15
#define Q 31
// static float z[N];
// static double filtered[N+2*PAD], energy[N];
static float z[SPAN];
static double filtered[SPAN+2*PAD], energy[SPAN];
static union {
    float sorted[N];
    double qrs[K][Q];
    struct { float wave[50][50], qrs[50][Q]; } pre;
} work;
static int peaks[K];

static double clip(double v, double lo, double hi) { return v<lo?lo:v>hi?hi:v; }
static int compare(const void *a, const void *b) {
    double x=*(const double *)a, y=*(const double *)b;
    return (x>y)-(x<y);
}
static int compare_float(const void *a, const void *b) {
    float x=*(const float *)a, y=*(const float *)b;
    return (x>y)-(x<y);
}
static double avg(const double *x,int n) {
    double s=0;
    for(int i=0;i<n;i++) s+=x[i];
    return n?s/n:0;
}
static double sd(const double *x,int n) {
    double m=avg(x,n),v=0;
    for(int i=0;i<n;i++) v+=(x[i]-m)*(x[i]-m);
    return n?sqrt(v/n):0;
}
static double median(const double *x,int n) {
    double v[K+1];
    if(!n) return 0;
    memcpy(v,x,n*sizeof(double));
    qsort(v,n,sizeof(double),compare);
    return (v[n/2]+v[(n-1)/2])*.5;
}
static double mad(const double *x,int n) {
    double v[K],m=median(x,n);
    for(int i=0;i<n;i++) v[i]=fabs(x[i]-m);
    return median(v,n);
}
static double maximum(const double *x,int n) {
    if (n<=0) return 0;
    double m=x[0];
    for(int i=1;i<n;i++) if(x[i]>m) m=x[i];
    return m;
}
static void top(float *f,const double *x,int n) {
    double a=-INFINITY,b=-INFINITY;
    for(int i=0;i<n;i++){
        if(x[i]>=a){ b=a; a=x[i]; }
        else if(x[i]>b) b=x[i];
    }
    f[0]=a; f[1]=b; f[2]=avg(x,n); f[3]=sd(x,n);
}

// Butterworth 6-30 Hz, fs 250, order 2. Match scipy SOS, odd extension,
// initial state and reverse pass. This is local to the completed 10 s window.
static void bandpass(int reverse) {
    const double sos[2][7]={
        {.06297370587483145,.1259474117496629,.06297370587483145,
         -1.1795445414204402,.5099827327512428,.6993317119246296,-.32578889428561564},
        {1,-2,1,-1.8115528060710313,.838125964066194,-.7623054177994628,.7623054177994625}
    };
    // int len=N+2*PAD;
    int len=span+2*PAD;
    double first=filtered[reverse?len-1:0];
    for(int section=0;section<2;section++){
        const double *b=sos[section];
        double s=b[5]*first,t=b[6]*first;
        for(int i=0;i<len;i++){
            int j=reverse?len-1-i:i;
            double x=filtered[j],y=b[0]*x+s;
            s=b[1]*x-b[3]*y+t; t=b[2]*x-b[4]*y;
            filtered[j]=y;
        }
    }
}
// static int reflect(int i) {return i<0?-1-i:i>=N?2*N-1-i:i;}
static int reflect(int i) {return i<0?-1-i:i>=span?2*span-1-i:i;}

// Resolve distance in descending height order before applying prominence.
static int locate(int *dst,double height,double prominence) {
    int chosen[K],n=0,total=0;
    for(;;){
        int best=-1;
        // for(int i=1;i<N-1;i++){
        for(int i=1;i<span-1;i++){
            if(energy[i]<height || energy[i]<=energy[i-1] || energy[i]<energy[i+1]) continue;
            if(best>=0 && energy[i]<energy[best]) continue;
            int ok=1;
            for(int j=0;j<n;j++) if(abs(i-chosen[j])<50){ok=0;break;}
            if(ok) best=i;
        }
        if(best<0 || n>=K) break;
        chosen[n++]=best;
        double h=energy[best],left=h,right=h;
        for(int j=best-1;j>=0 && energy[j]<=h;j--) left=fmin(left,energy[j]);
        // for(int j=best+1;j<N && energy[j]<=h;j++) right=fmin(right,energy[j]);
        for(int j=best+1;j<span && energy[j]<=h;j++) right=fmin(right,energy[j]);
        if(h-fmax(left,right)>=prominence){
            int j=total++;
            while(j>0 && dst[j-1]>best){dst[j]=dst[j-1];j--;}
            dst[j]=best;
        }
    }
    return total;
}
// Weak peaks are suppressed only if the same short delay repeats at least three times.
static int remove_doubles(int n) {
    if (n < 7) return n;
    double gaps[K];
    int candidate[K], k = 0;
    for (int i=0; i+1<n; ++i) {
        int d = peaks[i+1]-peaks[i];
        if (d<=65 && energy[peaks[i]]<.42*energy[peaks[i+1]] &&
            (!i || peaks[i]-peaks[i-1]>110)) {
            candidate[k]=i;
            gaps[k++]=d;
        }
    }
    if (k<3) return n;
    double typical=median(gaps,k);
    int omit[K]={0}, matches=0;
    for (int j=0; j<k; ++j) {
        if (fabs(gaps[j]-typical)<=7) {
            omit[candidate[j]]=1;
            ++matches;
        }
    }
    if (matches<3) return n;
    int used=0;
    for (int i=0; i<n; ++i) if (!omit[i]) peaks[used++]=peaks[i];
    return used;
}

static float normalize_vector(float *v,int len) {
    float sum=0;
    for (int i=0; i<len; ++i) sum+=v[i]*v[i];
    float mag=fmaxf(1.e-8f,sqrtf(sum));
    for (int i=0; i<len; ++i) v[i]/=mag;
    return mag;
}

// Only central peaks contribute. Neighbouring frames may inform RR but not the template.
// Reuse the QRS scratch area after the 119 base features have been computed.
static void pre_qrs(const float *x,const int *pos,int count,float *f) {
    float sum[50]={0}, center[Q]={0};
    double rr[K], similarity[K], ratio[K], location[K], variation[K];
    int beats[K], n=0;
    memset(f,0,10*sizeof(float));
    for (int i=1;i<count;++i) {
        int p=pos[i];
        rr[i-1]=p-pos[i-1];
        if (rr[i-1]<105) continue;
        beats[n]=i;
        float *u=work.pre.wave[n], *q=work.pre.qrs[n];
        float mean=0, slope=0;
        for(int j=0;j<50;++j) mean+=x[p-70+j];
        for(int j=0;j<50;++j) {
            u[j]=x[p-70+j]-mean/50;
            slope+=u[j]*(j-24.5f);
        }
        int peak=0;
        for(int j=0;j<50;++j) {
            u[j]-=(slope/10412.5f)*(j-24.5f);
            if(fabsf(u[j])>fabsf(u[peak])) peak=j;
        }
        location[n]=(peak-24.5f)/25;
        float mag=normalize_vector(u,50);
        float lo=x[p],hi=x[p],dv=0;
        for(int j=p-10;j<p;++j) { lo=fminf(lo,x[j]); hi=fmaxf(hi,x[j]); }
        ratio[n]=fmin(1,mag/sqrt(50.)/fmaxf(hi-lo,1.e-6f));
        for(int j=0;j<50;++j) {
            sum[j]+=u[j];
            if(j) dv+=(u[j]-u[j-1])*(u[j]-u[j-1]);
        }
        variation[n]=fmaxf(sqrtf(dv),1.e-8f);
        mean=0;
        for(int j=0;j<Q;++j) {
            q[j]=x[(int)clip(p+j-15,0,N-1)];
            mean+=q[j];
        }
        for(int j=0;j<Q;++j) q[j]-=mean/Q;
        normalize_vector(q,Q);
        for(int j=0;j<Q;++j) center[j]+=q[j];
        ++n;
    }
    if(!n) return;
    normalize_vector(center,Q);
    double med=median(rr,count-1), agreement=0;
    int kept=0,similar=0;
    for(int k=0;k<n;++k) {
        int i=beats[k];
        double product=0;
        float corr=0;
        for(int j=0;j<50;++j) product+=(double)work.pre.wave[k][j]*sum[j];
        for(int j=0;j<Q;++j) corr+=work.pre.qrs[k][j]*center[j];
        similarity[k]=(product-1)/(n>1?n-1:1);
        similar+=similarity[k]>.3;
        double prev=rr[i-1], post=i<count-1?rr[i]:0;
        int early=prev<.9*med && post>1.06*med;
        int unusual=corr<.75 && (prev<.95*med || prev<.86*post);
        kept+=!early && !unusual;
        agreement+=corr;
    }
    if(n>=3) {
        f[0]=avg(similarity,n); f[1]=sd(similarity,n); f[2]=(float)similar/n;
        f[3]=avg(ratio,n); f[4]=sd(ratio,n); f[5]=sd(location,n);
        f[6]=avg(variation,n); f[7]=sd(variation,n);
    }
    f[8]=(float)kept/n;
    f[9]=agreement/n;
}

// static int detect(const float *x) {
static int detect(const float *x,const float *left,const float *right,int *positions) {
    origin=left?ECG_CONTEXT:0;
    span=origin+N+(right?ECG_CONTEXT:0);
    double m=0,v=0;
    for(int i=0;i<N;i++){
        if(!isfinite(x[i])) return 0;
        m+=x[i];
    }
    m/=N;
    for(int i=0;i<N;i++) v+=(x[i]-m)*(x[i]-m);
    v=sqrt(v/N);
    if(v<1e-8) return 0;
    // for(int i=0;i<N;i++) filtered[PAD+i]=z[i]=(float)((x[i]-m)/v);
    for(int i=0;i<span;i++){
        float a=i<origin?left[i]:i<origin+N?x[i-origin]:right[i-origin-N];
        if(!isfinite(a)) return 0;
        filtered[PAD+i]=z[i]=(float)((a-m)/v);
    }
    for(int i=1;i<=PAD;i++){
        filtered[PAD-i]=2*z[0]-z[i];
        // filtered[PAD+N-1+i]=2*z[N-1]-z[N-1-i];
        filtered[PAD+span-1+i]=2*z[span-1]-z[span-1-i];
    }
    bandpass(0); bandpass(1);
    double sum=0;
    for(int i=-10;i<10;i++){
        double u=filtered[PAD+reflect(i)]; sum+=u*u;
    }
    // for(int i=0;i<N;i++){
        // energy[i]=sum/20; work.sorted[i]=(float)energy[i];
    for(int i=0;i<span;i++){
        energy[i]=sum/20;
        if(i>=origin && i<origin+N) work.sorted[i-origin]=(float)energy[i];
        double a=filtered[PAD+reflect(i-10)],b=filtered[PAD+reflect(i+10)];
        sum+=b*b-a*a;
    }
    qsort(work.sorted,N,sizeof(float),compare_float);
    double h=.96*work.sorted[2399]+.04*work.sorted[2400];
    int n=locate(peaks,.19*h,.10*h);
    if(n>=3){
        double gaps[K];
        for(int i=0;i<n-1;i++) gaps[i]=peaks[i+1]-peaks[i];
        double mid=median(gaps,n-1),d=fmax(55,.4*mid);
        if(maximum(gaps,n-1)>1.4*mid){
            int weak[K],merged[K],nw=locate(weak,.05*h,.025*h),used=0;
            for(int i=0;i<n;i++){
                if(used>=K) return 0;
                merged[used++]=peaks[i];
                if(i==n-1 || gaps[i]<=1.4*mid) continue;
                int pos=-1;
                for(int j=0;j<nw;j++)
                    if(weak[j]>=peaks[i]+d && weak[j]<=peaks[i+1]-d &&
                       (pos<0 || energy[weak[j]]>energy[pos])) pos=weak[j];
                if(pos>=0 && used<K) merged[used++]=pos;
            }
            memcpy(peaks,merged,used*sizeof(int)); n=used;
        }
    }
    n=remove_doubles(n);
    for(int i=0;i<n;i++){
        int a=peaks[i],best=a>16?a-16:0;
        // for(int j=best+1;j<=a+16 && j<N;j++) if(fabs(z[j])>fabs(z[best])) best=j;
        for(int j=best+1;j<=a+16 && j<span;j++) if(fabs(z[j])>fabs(z[best])) best=j;
        // peaks[i]=best;
    // }
    // return n;
        peaks[i]=best;
    }
    int lo=0,hi=n;
    while(lo<n && peaks[lo]<origin) ++lo;
    while(hi>lo && peaks[hi-1]>=origin+N) --hi;
    const int count=hi-lo;
    if(count>50) return 0;
    if(positions) for(int i=0;i<count;++i) positions[i]=peaks[lo+i]-origin;
    // Context contributes an RR pair only around a short-long central beat.
    if(count>=4 && count<49 && (left || right)){
        double gaps[K];
        for(int i=0;i<count-1;i++) gaps[i]=peaks[lo+i+1]-peaks[lo+i];
        double mrr=median(gaps,count-1);
        if(lo>0 && peaks[lo]-origin<125 && peaks[lo]-peaks[lo-1]<.90*mrr &&
           peaks[lo+1]-peaks[lo]>1.06*mrr) --lo;
        if(hi<n && origin+N-peaks[hi-1]<=125 && peaks[hi-1]-peaks[hi-2]<.90*mrr &&
           peaks[hi]-peaks[hi-1]>1.06*mrr) ++hi;
    }
    featureBeats=hi-lo;
    memmove(peaks,peaks+lo,featureBeats*sizeof(*peaks));
    return count;
}

// Raw ADC and filtered signal share the same acquisition indices. Allow
// +/-40 ms for the filter delay and peak localization. Proximity is only
// descriptive, especially when clipping itself distorts the detected peaks.
void ecg_analyze_clipping(const float *samples, const uint16_t *raw, ECGClipReport *report) {
    ecg_analyze_context(samples,NULL,NULL,raw,report);
}

void ecg_analyze_context(const float *samples, const float *left, const float *right,
                         const uint16_t *raw, ECGClipReport *report) {
    ECGClipReport r = {0};
    unsigned run = 0, clean = 0;
    int nearby[K] = {0};
    for (int i = 0; i < N; ++i) {
        if (raw[i] == 0 || raw[i] >= 4095) {
            if (raw[i] == 0) ++r.adc_zero;
            else ++r.adc_max;
            if (run == 0) ++r.runs;
            if (++run > r.longest_run) r.longest_run = run;
            if (run == (unsigned)i + 1) r.prefix = run;
            clean = 0;
        } else {
            if (run == 1) ++r.singletons;
            run = 0;
            if (++clean > r.longest_clean) r.longest_clean = clean;
        }
    }
    r.suffix = run;
    if (run == 1) ++r.singletons;

    // Use the model's detector on this worker only. Never update ECGHistory.
    // const int n = detect(samples);
    int central[K];
    const int n = detect(samples,left,right,central);
    r.r_peaks = (unsigned)n;
    for (int i = 0; i < N; ++i) {
        if (raw[i] != 0 && raw[i] < 4095) continue;
        int hit = 0;
        for (int p = 0; p < n; ++p) {
            // if (abs(peaks[p] - i) <= ECG_CLIP_RADIUS) {
            if (abs(central[p] - i) <= ECG_CLIP_RADIUS) {
                nearby[p] = 1;
                hit = 1;
            }
        }
        r.clipped_near_r += hit;
    }
    for (int p = 0; p < n; ++p) r.r_near_clip += nearby[p];
    *report = r;
}

// r is in seconds, s is normalized by the median RR. Replacing adjacent
// pairs only affects these derived statistics, never the source waveform.
static void correction(float *f,const int *mask,int n,double m,
                       const double *r,const double *s,const double *hit) {
    double x[K],bg[K],diff[K],absdiff[K],left[K],right[K],mid[K],gap[K];
    int last=-1,count=0,removed[K]={0},remaining=0,repeat=0;
    double shape=0,ratio=0,error=0;
    memcpy(x,r,n*sizeof(double));
    for(int i=0;i<n-1;i++){
        if(!mask[i] || (i && mask[i-1])) continue;
        x[i]=x[i+1]=(r[i]+r[i+1])*.5;
        removed[i]=removed[i+1]=1;
        left[count]=s[i]; right[count]=s[i+1]; mid[count]=x[i]/m;
        shape+=hit[i]; ratio+=1-s[i]/s[i+1]; error+=fabs(mid[count]-1);
        if(count){gap[count-1]=i-last; repeat+=i-last==2;}
        last=i; count++;
    }
    int jumps=0;
    for(int i=0;i<n;i++){
        if(!removed[i]) bg[remaining++]=r[i];
        if(i){
            diff[i-1]=(x[i]-x[i-1])/m;
            absdiff[i-1]=fabs(diff[i-1]); jumps+=absdiff[i-1]>.1;
        }
    }
    double orig=sd(r,n)/avg(r,n),cv=sd(x,n)/avg(x,n);
    f[0]=cv; f[1]=orig-cv; f[2]=(orig-cv)/fmax(.02,orig);
    f[3]=avg(absdiff,n-1); f[4]=sd(diff,n-1); f[5]=maximum(absdiff,n-1);
    f[6]=mad(x,n)/m; f[7]=(double)jumps/(n-1); f[8]=(double)count/n;
    f[9]=(double)remaining/n;
    f[10]=sd(left,count); f[11]=sd(right,count);
    f[12]=count?error/count:0; f[13]=sd(mid,count);
    f[14]=count?shape/count:0; f[15]=count?ratio/count:0;
    f[16]=count>1?(double)repeat/(count-1):0; f[17]=count>1?sd(gap,count-1):0;
    f[18]=remaining>1?sd(bg,remaining)/avg(bg,remaining):0;
    f[19]=remaining>=3; f[20]=count>=2;
}
static double dot(const double *x,const double *y) {
    double v=0;
    for(int j=0;j<Q;j++) v+=x[j]*y[j];
    return v;
}
int ecg_features(const float *signal,float *f) {
    return ecg_features_context(signal,NULL,NULL,f,NULL);
}

int ecg_features_context(const float *signal,const float *left,const float *right,
                         float *f,int *positions) {
    // int beats=detect(signal);
    // if(beats<4) return 0;
    // int count=detect(signal,left,right,positions);
    int central[K];
    if (!positions) positions=central;
    int count=detect(signal,left,right,positions);
    if(count<4) return 0;
    int beats=featureBeats;
    int n=beats-1,l=n-1,p=0;
    double r[K],s[K],d[K],shorter[K],delta[K],step[K],neg[K],ab[K],two[K],skip[K],res[K];
    for(int i=0;i<n;i++) r[i]=(float)((peaks[i+1]-peaks[i])/250.);
    double m=fmax(.18,median(r,n)),dsum=0;
    int slow=0,fast=0,c6=0,c12=0;
    for(int i=0;i<n;i++){
        s[i]=clip(r[i]/m,.2,3); delta[i]=s[i]-1;
        d[i]=fabs(delta[i]); shorter[i]=fmax(0,-delta[i]); dsum+=d[i];
        slow+=s[i]>1.2; fast+=s[i]<.8;
    }
    double power=0,irreg=0,minratio=100;
    int big=0,alt=0,strong=0,pairs=0;
    for(int i=0;i<n;i++){
        for(int j=0;j<n;j++){
            double distance=fabs(s[i]-s[j]);
            c6+=distance<.06; c12+=distance<.12;
        }
        if(i>=l) continue;
        step[i]=s[i+1]-s[i]; neg[i]=-step[i]; ab[i]=fabs(step[i]);
        power+=step[i]*step[i]; big+=ab[i]>.1;
        if(step[i]>step[p]) p=i;
        two[i]=s[i]+s[i+1]; irreg+=fabs(two[i]-2);
        minratio=fmin(minratio,s[i]/s[i+1]); pairs+=s[i]<.9 && s[i+1]>1.06;
        if(i){
            skip[i-1]=s[i+1]-s[i-1];
            if(step[i]*step[i-1]<0){alt++; strong+=ab[i]>.1 && ab[i-1]>.1;}
        }
    }
    int u=0;
    for(int i=0;i<n;i++) if(i!=p && i!=p+1) res[u++]=s[i];
    f[0]=m; f[1]=avg(s,n); f[2]=sd(s,n); f[3]=mad(s,n);
    f[4]=sqrt(power/l); f[5]=avg(ab,l); f[6]=sd(skip,l-1);
    for(int i=0;i<l-1;i++) skip[i]=fabs(skip[i]);
    f[7]=avg(skip,l-1); f[8]=(double)big/l; f[9]=(double)fast/n; f[10]=(double)slow/n;
    f[11]=(double)c6/(n*n); f[12]=(double)c12/(n*n); f[13]=median(ab,l);
    f[14]=(double)alt/(l-1); f[15]=irreg/l; f[16]=maximum(d,n)/(dsum+.01);
    top(f+17,step,l); top(f+21,neg,l); top(f+25,shorter,n); top(f+29,delta,n); top(f+33,d,n);
    f[37]=s[p]; f[38]=s[p+1]; f[39]=s[p]/s[p+1]; f[40]=two[p]-2;
    f[41]=minratio; f[42]=(double)pairs/l; f[43]=sd(res,u); f[44]=mad(res,u);
    for(int i=0;i<u;i++) res[i]=fabs(res[i]-1);
    f[45]=avg(res,u); f[46]=maximum(res,u);
    f[47]=step[p]/(.03+median(ab,l)); f[48]=f[43]/(.01+sd(s,n));

    // Median template of 31 samples centered on each detected R peak.
    double (*q)[Q]=work.qrs,tm[Q],column[K],dist[K+1]={0};
    for(int i=0;i<beats;i++){
        // for(int j=0;j<Q;j++) q[i][j]=z[(int)clip(peaks[i]+j-15,0,N-1)];
        for(int j=0;j<Q;j++) q[i][j]=z[(int)clip(peaks[i]+j-15,0,span-1)];
        double mean=avg(q[i],Q);
        for(int j=0;j<Q;j++) q[i][j]-=mean;
        double norm=fmax(1e-6,sqrt(dot(q[i],q[i])));
        for(int j=0;j<Q;j++) q[i][j]/=norm;
    }
    for(int j=0;j<Q;j++){
        for(int i=0;i<beats;i++) column[i]=q[i][j];
        tm[j]=median(column,beats);
    }
    double length=sqrt(dot(tm,tm));
    int far=0,near=0;
    for(int i=0;i<beats;i++){
        dist[i]=fmax(0,1-dot(q[i],tm)/fmax(length,1e-6));
        far+=dist[i]>.25; near+=dist[i]>.1;
    }
    top(f+49,dist,beats+1);
    f[53]=(double)far/beats; f[54]=median(dist,beats);
    f[55]=(double)near/beats; f[56]=fmin(1,length);
    const double *hit=dist+1;
    int shape[K],timing[K],pattern[K],shape_count=0,multi=0,rep=0,reg=0;
    double jump=0,weighted=0,contrast=0,score=0;
    for(int i=0;i<l;i++){
        double ratio=s[i]/s[i+1];
        int shortlong=ratio<.86;
        shape[i]=shortlong && hit[i]>.25; shape_count+=shape[i];
        timing[i]=shortlong && s[i]<.95 && s[i+1]>1.02;
        jump=fmax(jump,hit[i]*step[i]); weighted=fmax(weighted,(1-ratio)*hit[i]);
        double a=clip(dot(q[i],q[i+1]),-1,1),b=clip(dot(q[i+1],q[i+2]),-1,1);
        double c=clip((clip(dot(q[i],q[i+2]),-1,1)-.5*(a+b))/2,0,1);
        pattern[i]=shortlong && c>.18;
        contrast+=c; multi+=c>.25; rep+=shortlong && c>.25;
        score+=shortlong*c; reg+=shortlong && fabs(two[i]/2-1)<.12;
    }
    f[57]=hit[p]; f[58]=jump; f[59]=(double)shape_count/l; f[60]=weighted;
    correction(f+61,shape,n,m,r,s,hit);
    correction(f+82,timing,n,m,r,s,hit);
    if(beats>=5){
        float tmp[21];
        correction(tmp,pattern,n,m,r,s,hit);
        f[103]=sd(two,l)/avg(two,l); f[104]=f[103]/fmax(.02,sd(r,n)/avg(r,n));
        f[105]=(double)strong/(l-1); f[106]=contrast/l; f[107]=(double)multi/l;
        f[108]=(double)rep/l; f[109]=score/l; f[110]=(double)reg/l;
        const int take[]={0,2,10,11,16,18,19,20};
        for(int i=0;i<8;i++) f[111+i]=tmp[take[i]];
    } else memset(f+103,0,16*sizeof(float));
    pre_qrs(signal,positions,count,f+119);
    // return beats;
    return count;
}

static const float *dense(const float *w,const float *x,int inputs,float *y,int outputs) {
    const float *bias=w+inputs*outputs;
    for(int i=0;i<outputs;i++){
        float v=bias[i];
        for(int j=0;j<inputs;j++) v+=*w++ * x[j];
        // y[i]=outputs>1?fmaxf(0,v):v;
        // The three Fusion logits and the single binary logits are linear.
        y[i]=outputs>3?fmaxf(0,v):v;
    }
    return bias+outputs;
}
static float model(const float *w,const float *f,int n) {
    // float x[119],a[32],b[16],logit;
    float x[127],a[32],b[16],logit;
    for(int i=0;i<n;i++) x[i]=clip((f[i]-w[i])/w[n+i],-5,5);
    w=dense(w+2*n,x,n,a,32);
    w=dense(w,a,32,b,16);
    dense(w,b,16,&logit,1);
    return 1.f/(1.f+expf(-logit));
}
int ecg_decide(ECGHistory *h,float af,float ect) {
    // int n=h->count,votes=0,label;
    // double sum=0;
    // for(int i=0;i<n;i++){
        // sum+=h->af[i]; votes+=h->af[i]<.5 && h->ect[i]>=.5;
    // }
    // double context=(sum+(5-n)*af)/5;
    // double smooth=af*(1-.15*n)+.15*sum;
    // if(af>=.5 && af<.95 && ect>=.75 && context<.35 && votes>=2) label=2;
    // else if(af>=.5 || (ect>=.5 && af>=.02 && smooth>=ect/(1.+ect))) label=1;
    // else label=ect>=.5?2:0;
    // if(n==5){
        // memmove(h->af,h->af+1,4*sizeof(float));
        // memmove(h->ect,h->ect+1,4*sizeof(float)); n--;
    // }
    // h->af[n]=af; h->ect[n]=ect; h->count=n+1;
    // A transition clears Fusion's context only. The gate still sees five raw scores.
    int n=h->count;
    int used=n ? h->used : 0;
    if(n>=5) {
        float recent=0, last=h->af[n-1];
        for(int j=1;j<=5;++j) recent+=h->af[n-j];
        if((af>.85f && last>.85f && recent/5<.45f) ||
           (af<.15f && last<.15f && recent/5>.55f)) used=0;
    }
    int n5=used<5?used:5, votes=0;
    double ps=0,es=0;
    float all_p=0,all_e=0;
    for(int j=1;j<=used;++j) {
        float a=h->af[n-j], e=h->ect[n-j];
        all_p+=a; all_e+=e;
        if(j<=5) { ps+=a; es+=e; votes+=a<.5f && e>=.5f; }
    }
    float x[9]={af,ect,(ps+(5-n5)*(double)af)/5,(es+(5-n5)*(double)ect)/5,
                .15*ps+(1-.15*n5)*af,votes/5.f,af*ect,
                (all_p+af)/(1+used),(all_e+ect)/(1+used)};
    const float *w=ecg_weights+7546;
    for(int j=0;j<9;++j) x[j]=clip((x[j]-w[j])/w[9+j],-5,5);
    float hidden[16], logits[3];
    w=dense(w+18,x,9,hidden,16);
    dense(w,hidden,16,logits,3);
    if(af<.05f) logits[1]=-1.e4f;
    int label=0;
    for(int j=1;j<3;++j) if(logits[j]>logits[label]) label=j;
    if(n==ECG_HISTORY) {
        --n;
        memmove(h->af,h->af+1,n*sizeof(float));
        memmove(h->ect,h->ect+1,n*sizeof(float));
    }
    h->af[n]=af; h->ect[n]=ect; h->count=n+1;
    h->used=used<ECG_HISTORY?used+1:used;
    return label;
}
int ecg_infer(const float *x,ECGHistory *history,ECGDecision *out) {
    return ecg_infer_context(x,NULL,NULL,history,out);
}

int ecg_infer_context(const float *x,const float *left,const float *right,
                      ECGHistory *history,ECGDecision *out) {
    // float features[119];
    float features[ECG_FEATURES];
    *out=(ECGDecision){.label=-1};
    // out->peaks=ecg_features(x,features);
    out->peaks=ecg_features_context(x,left,right,features,NULL);
    if(!out->peaks){ history->count=0; return 0; }
    // out->af=model(ecg_weights,features,119);
    // out->ect=model(ecg_weights+4623,features,61);
    // out->label=ecg_decide(history,out->af,out->ect);
    out->af=model(ecg_weights,features,127);
    out->ect=model(ecg_weights+4895,features,61);
    if(features[118]>.5f) {
        float trust=features[127]*clip(features[128],0,1);
        float mix=out->ect*(1-trust);
        // Training medians become zeros after standardization.
        memcpy(features+119,ecg_weights+119,8*sizeof(float));
        float neutral=model(ecg_weights,features,127);
        out->af=(1-mix)*out->af+mix*neutral;
    }
    out->label=ecg_decide(history,out->af,out->ect);
    if(features[105]>=.8f && features[104]<=.5f && features[106]>=.25f)
        out->label=2;
    return 1;
}

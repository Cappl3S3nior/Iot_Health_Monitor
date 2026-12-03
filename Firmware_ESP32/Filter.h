#include <math.h>
#include <stdint.h>

void filterReset();
float medianFilter(float newVal, float buf[3], uint8_t &count);
float movingAverageFilter(float newVal, float &prevAvg, float alpha = 0.3);

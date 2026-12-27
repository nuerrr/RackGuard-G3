/* wdg.h : independent watchdog (IWDG) */
#ifndef WDG_H
#define WDG_H
void wdg_start(void);   /* once started it cannot be stopped until the next reset */
void wdg_feed(void);    /* "I am alive": call once at the END of every healthy loop pass */
#endif

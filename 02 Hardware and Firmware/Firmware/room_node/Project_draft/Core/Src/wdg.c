/* wdg.c : independent watchdog clocked by the LSI (~40 kHz), works on STM32F1 and F3.
 * Keep IWDG and WWDG DEACTIVATED in CubeMX: this file starts the watchdog itself. */
#include "wdg.h"
#include "app_config.h"
#include "main.h"

#define LSI_HZ          40000U
#define IWDG_PRESCALER  4U                      /* register value 4 = divide by 64 */
#define IWDG_TICK_HZ    (LSI_HZ / 64U)          /* 625 ticks per second */
#define IWDG_RELOAD     ((WDG_TIMEOUT_MS * IWDG_TICK_HZ) / 1000U - 1U)

#if (IWDG_RELOAD > 4095U)
#error "WDG_TIMEOUT_MS too long for this prescaler (max about 6.5 s)"
#endif

void wdg_start(void)
{
    /* freeze the watchdog while the debugger halts the CPU, otherwise breakpoints reset the chip */
#if defined(DBGMCU_APB1_FZ_DBG_IWDG_STOP)          /* STM32F3 / F4 */
    DBGMCU->APB1FZ |= DBGMCU_APB1_FZ_DBG_IWDG_STOP;
#elif defined(DBGMCU_CR_DBG_IWDG_STOP)             /* STM32F1 (Blue Pill) */
    DBGMCU->CR |= DBGMCU_CR_DBG_IWDG_STOP;
#endif
    IWDG->KR  = 0xCCCCU;            /* start first: this also switches on the LSI */
    IWDG->KR  = 0x5555U;            /* unlock PR and RLR */
    IWDG->PR  = IWDG_PRESCALER;
    IWDG->RLR = IWDG_RELOAD;
    while (IWDG->SR != 0U) { }      /* wait until the new values are latched */
    IWDG->KR  = 0xAAAAU;            /* reload the counter */
}

void wdg_feed(void) { IWDG->KR = 0xAAAAU; }

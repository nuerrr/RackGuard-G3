#include "cmd.h"
#include "uart_io.h"
#include "app_config.h"
#include <string.h>
#include <ctype.h>
#include <stdlib.h>

static line_reader_t s_lr;

/* "29.5" / "29" / "-3.25" -> hundredths; false if not a number */
static int parse_x100(const char *s, int16_t *out)
{
    int sign = 1;
    while (*s == ' ') { s++; }
    if (*s == '-') { sign = -1; s++; }
    if (!isdigit((unsigned char)*s)) { return 0; }
    long whole = strtol(s, (char **)&s, 10);
    long frac = 0;
    if (*s == '.') {
        s++;
        if (isdigit((unsigned char)*s)) { frac = (*s - '0') * 10; s++; }
        if (isdigit((unsigned char)*s)) { frac += (*s - '0'); }
    }
    *out = (int16_t)(sign * (whole * 100 + frac));
    return 1;
}

static cmd_t parse(char *line, int16_t *arg)
{
    for (char *p = line; *p; p++) { *p = (char)toupper((unsigned char)*p); }   /* accept lower case */

    if (strcmp(line, "HELP")   == 0) { return CMD_HELP; }
    if (strcmp(line, "GET")    == 0) { return CMD_GET; }
    if (strcmp(line, "STATUS") == 0) { return CMD_STATUS; }
    if (strcmp(line, "REPORT") == 0) { return CMD_REPORT; }
#if DEBUG_FAULT_INJECTION
    if (strncmp(line, "SIM TEMP ", 9) == 0) { return parse_x100(line + 9, arg) ? CMD_SIM_TEMP : CMD_UNKNOWN; }
    if (strcmp(line, "SIM OFF")   == 0) { return CMD_SIM_OFF; }
    if (strcmp(line, "FAULT ON")  == 0) { return CMD_FAULT_ON; }
    if (strcmp(line, "FAULT OFF") == 0) { return CMD_FAULT_OFF; }
    if (strcmp(line, "NET OFF")   == 0) { return CMD_NET_OFF; }
    if (strcmp(line, "NET ON")    == 0) { return CMD_NET_ON; }
    if (strcmp(line, "FAST ON")   == 0) { return CMD_FAST_ON; }
    if (strcmp(line, "FAST OFF")  == 0) { return CMD_FAST_OFF; }
    if (strcmp(line, "HANG")      == 0) { return CMD_HANG; }
#endif
    (void)arg;
    return CMD_UNKNOWN;
}

cmd_t cmd_poll(int16_t *arg_x100)
{
    char line[LINE_MAX_LEN];
    if (uart_io_get_line(PORT_CONSOLE, &s_lr, line, sizeof line)) { return parse(line, arg_x100); }
    return CMD_NONE;
}

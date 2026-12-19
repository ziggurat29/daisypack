/* Shared by the Daisy Seed components: the SDK, the register and diagnostic
 * definitions, and the few functions components export to one another.
 * Each is documented at its definition. */
#ifndef DS_COMP_H
#define DS_COMP_H

#include "daisy_seed_diag.h"
#include "daisypack_comp.h"

#define dsb() __asm__ volatile("dsb" : : : "memory")
#define isb() __asm__ volatile("isb" : : : "memory")

/* ds_bkp */
void ds_bkp_enable(void);

/* ds_cache_util */
void ds_dcache_setway(u32 op);
void ds_caches_on(int ic, int dc);

/* ds_cache_handoff, or ds_nomaint (test only): the alternatives of the
 * group ds_dcache_clean_all */
void ds_dcache_clean_all(void);

/* ds_ccr_now, or ds_cache_enable: the alternatives of the group
 * ds_launcher_ccr */
u32 ds_launcher_ccr(void);

#endif

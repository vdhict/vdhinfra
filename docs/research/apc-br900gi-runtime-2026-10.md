# APC BR900GI: specified runtime at ~280 W, and runtime calibration

All figures come from pages fetched live on **2026-10-13**. Screenshots and the datasheet PDF are in
`docs/research/apc-br900gi-runtime-2026-10/`, with SHA-256 hashes at the end of this doc.

## Question
What runtime does APC/Schneider specify for the Back-UPS Pro 900 **BR900GI** (230 V, cartridge APCRBC123) at about
280 W, and at 270 W and 300 W? And what does APC say about runtime re-learning after a battery replacement?

## TL;DR
- **Specified runtime for BR900GI at 280 W: 15 min 26 sec.** At 270 W it is 16 min 18 sec, and at 300 W it is
  13 min 54 sec. The 280 W and 270 W values come from the tooltip on APC's own runtime graph. The 300 W value also
  appears in APC's published table, and the tooltip matches it, which cross-checks the tooltip.
- The basis is APC's own caveat: "new, fully charged batteries and a balanced resistive load (PF = 1.0)". A computer
  or server load has a PF below 1.0, so real runtime will be somewhat lower even when the battery is healthy.
- **Watch for SKU confusion.** The successor **BR900MI** gives only **10 min 42 sec** at 280 W. A dealer or support
  agent who quotes the BR900MI chart would understate what a BR900GI should deliver by about 30 %.
- **Calibration:** the BR900GI user guide documents **no runtime-calibration function**. It documents only a
  battery **self-test**, which runs automatically at power-on or manually by holding a button for 6 s. APC's
  runtime-calibration procedures, a full discharge at 30 % load or more, are published **only for Smart-UPS and
  SMX/SMT/SRT**. For Back-UPS I found no official statement that the firmware re-learns runtime after a battery
  swap. Could not verify.

## What APC publishes for BR900GI

**Identity (datasheet, se.com, generated 13 Oct 2026):** "APC Power-Saving Back-UPS Pro 900, 900VA, 230V / BR900GI",
"Discontinued on: 25 Aug 2023". Rated power is 540 W / 900 VA. "Replacement battery APCRBC123", "Battery capacity
7.0 Ah", "Battery voltage 24 V", "Battery life 3…5 year(s)", "Typical recharge time 8h", "Warranty (in months) 24".
The 540 W rating puts 280 W at **51.9 %** load.

**Runtime table (se.com runtime-graph page for BR900GI, rendered with Playwright):**

| Load | 54 W | 100 W | 150 W | 200 W | 250 W | 300 W | 350 W | 400 W | 450 W | 500 W | 540 W |
|---|---|---|---|---|---|---|---|---|---|---|---|
| BR900GI | 1 h 54 min | 58 min | 36 min | 24 min 50 sec | 18 min 14 sec | **13 min 54 sec** | 10 min 51 sec | 8 min 37 sec | 6 min 54 sec | 5 min 32 sec | 4 min 38 sec |

**Graph tooltips at the requested points.** Each reads "Estimated runtime for <W> / BR900GI <time>":

| Load | APC's stated runtime | In table? |
|---|---|---|
| 270 W | **16 min 18 sec** | no (tooltip only) |
| 280 W | **15 min 26 sec** | no (tooltip only) |
| 300 W | **13 min 54 sec** | yes, identical to the table |

APC's footnote on the page reads: "This graph is based on actual measured runtime data. All measurements were taken
with new, fully charged batteries and a balanced resistive load (PF = 1.0). Actual runtimes may vary from the values
of this graph."

**User guide (GLIN-7YYEY3 R3, EN 990-3837C, "Back-UPS Pro 900", Model BR900GI):** "On-Battery Runtime: Go to:
www.apc.com". The guide gives no runtime figures of its own, so the chart above is the official figure. It names the
replacement part as "Battery replacement part for Back-UPS Pro BR900 is APCRBC123". The warranty clause reads "three
(3) years from the date of purchase, valid in European Community". That differs from the datasheet's "24" months; for
an EU purchase, quote the user guide.

## Variants. Do not mix these up.

| SKU | Status / outlets | 280 W runtime (APC graph) | Note |
|---|---|---|---|
| **BR900GI** | discontinued 25 Aug 2023, IEC C13 | **15 min 26 sec** | the unit in question |
| BR900MI | the listed replacement for BR900GI, 6x IEC C13 | 10 min 42 sec (300 W: 9 min 32 sec; 540 W: 2 min 29 sec) | different curve, lower runtime |
| BR1500GI | 1500 VA / 865 W, 10x IEC C13 | not hovered; table: 200 W 31 min, 300 W 19 min 43 sec | different model, not comparable |
| BR900G-FR | French-socket variant | **could not verify**: the se.com/nl product URL redirected to "all-products" | |

## Calibration and re-learning after a battery replacement

- **The BR900GI user guide** (Function Button Quick Reference) lists "Self-Test (manual), 6 [s], On: The Back-UPS will
  perform a test of the internal battery. Note: This will happen automatically when the Back-UPS is turned ON."
  It also lists "Chirps for 1 Minute every 5 hours: Battery fails the automatic diagnostic test and should be
  replaced", and, for low backup time, "Charge the battery cartridge for 16 hours". The only "calibration" in the guide
  is the **Master Outlet threshold** calibration, which has nothing to do with runtime. The guide has **no runtime
  calibration, deep-discharge procedure or re-learn statement**.
- **Smart-UPS only (FA284198, "How do I perform a Battery Calibration on my Smart-UPS?"):** charge the battery
  "to 100% before beginning Calibration", use "at least a 30% load", calibrate "no more than once every 6 months (if
  needed)". The FAQ also notes that the runtime shown while online is only an estimate. **Scope is Smart-UPS, not
  Back-UPS.**
- **SMX/SMT/SRT/SRTL only (FA314748):** "the actual run time during a power outage is not affected by whether a run
  time calibration had been performed", and "the UPS re-calibrates the estimated run time based on the actual run
  time during the last outage or discharge". **Scope excludes Back-UPS.**
- **Could not verify:** the community.se.com threads on Back-UPS Pro calibration (293195, 290436, 510929) return
  Akamai "Access Denied" (403) to both WebFetch and Playwright. FA408884 and FA158931 (Back-UPS self-test and
  replace-battery FAQs) return 404. Nothing from these pages is cited.

**Practical reading for the warranty case.** On a BR900GI, the displayed runtime estimate is not evidence of battery
capacity. Run the documented procedure: charge for 16 h, run the self-test, then take a **timed discharge at a known
load**. Compare the measured minutes with the 15 min 26 sec at 280 W, correcting for PF below 1. That comparison
does not depend on whether the firmware re-learns anything.

## Sources (all fetched 2026-10-13)
- BR900GI product page: https://www.se.com/nl/en/product/BR900GI/apc-powersaving-backups-pro-900-900va-230v/ (Playwright; www.apc.com/nl/en/product/BR900GI/ 301-redirects here)
- BR900GI runtime graph and table: https://www.se.com/nl/en/products-runtime-graph/BR900GI/apc-powersaving-backups-pro-900-900va-230v/ (Playwright with tooltip hover)
- BR900GI datasheet: https://www.se.com/nl/en/product/download-pdf/BR900GI?filename=Schneider+Electric_APC-BackUPS-Pro_BR900GI.pdf (curl got 403; downloaded through the browser click)
- BR900GI user guide: https://download.schneider-electric.com/files?p_enDocType=User+guide&p_File_Name=GLIN-7YYEY3_R3_EN.pdf&p_Doc_Ref=SPD_GLIN-7YYEY3_EN
- BR900MI runtime graph: https://www.se.com/nl/en/products-runtime-graph/BR900MI/apc-backups-pro-900va-540w-tower-230v-6x-iec-c13-outlets-avr-lcd-user-replaceable-battery/
- BR1500GI runtime graph: https://www.se.com/nl/en/products-runtime-graph/BR1500GI/apc-backups-pro-1500va-865w-tower-230v-10x-iec-c13-outlets-avr-lcd-user-replaceable-battery/
- Smart-UPS calibration FAQ FA284198: https://www.se.com/us/en/faqs/FA284198/
- SMX/SMT/SRT calibration FAQ FA314748: https://www.se.com/au/en/faqs/FA314748/

Evidence (SHA-256), in `docs/research/apc-br900gi-runtime-2026-10/`:
`br900gi-runtime-table-20261013.png` cdf4a654…a0, `br900gi-tooltip-270w-20261013.png` e28ccc1d…57,
`br900gi-tooltip-280w-20261013.png` 0747ae71…d8, `br900gi-tooltip-300w-20261013.png` 4c93d0ae…4f,
`br900mi-runtime-20261013.png` 50c96373…0c, `br1500gi-runtime-20261013.png` b8e8bb9e…8c,
`br900gi-datasheet-20261013.pdf` 78e44882…d3. User guide PDF (not copied) 3704f67f…dc.

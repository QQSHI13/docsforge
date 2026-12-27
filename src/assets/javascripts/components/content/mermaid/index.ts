import {
  Observable,
  map,
  of,
  shareReplay,
  tap
} from "rxjs"

import { watchScript } from "~/browser"
import { h } from "~/utilities"

import { Component } from "../../_"

/* Global `mermaid` is provided by the vendored script loaded via fetchScripts(). */
declare const mermaid: any

/**
 * Surface overrides inside the shadow root for shapes Mermaid 13 fills with
 * hardcoded palette colors (`rect.actor` and cluster `<rect>`) instead of
 * `--mermaid-*` variables. Sequence `text.actor` has its own class (`actor-box`)
 * so `rect.actor` never targets text. Reading custom properties keeps light,
 * dark and accent palette changes live without re-rendering.
 */
const MERMAID_SHADOW_CSS = `
  rect.actor {
    fill: var(--mermaid-actorBkg, var(--md-mermaid-label-bg-color, transparent)) !important;
    stroke: var(--mermaid-actorBorder, var(--md-mermaid-node-fg-color, currentColor)) !important;
  }
  g.cluster > rect {
    fill: var(--mermaid-clusterBkg, var(--md-mermaid-label-bg-color, transparent)) !important;
    stroke: var(--mermaid-clusterBorder, var(--md-mermaid-node-fg-color, currentColor)) !important;
  }
  text.labelText, text.loopText {
    fill: var(--mermaid-labelTextColor, var(--mermaid-textColor, currentColor));
  }
`

/* ----------------------------------------------------------------------------
 * Types
 * ------------------------------------------------------------------------- */

/**
 * Mermaid diagram
 */
export interface Mermaid {}

/* ----------------------------------------------------------------------------
 * Data
 * ------------------------------------------------------------------------- */

/**
 * Mermaid instance observable
 */
let mermaid$: Observable<void>

/**
 * Global sequence number for diagrams
 */
let sequence = 0

/* ----------------------------------------------------------------------------
 * Helper functions
 * ------------------------------------------------------------------------- */

/**
 * Fetch Mermaid script
 *
 * @returns Mermaid scripts observable
 */
function fetchScripts(): Observable<void> {
  const raw = (window as any).docsforge?.mermaidUrl
  // `mermaidUrl` may be page-relative (e.g. "assets/javascripts/mermaid.min.js"
  // or "../assets/javascripts/mermaid.min.js"). Never resolve it against the
  // live `location.href`, which changes on instant navigation — an inline
  // script outside the replaced container still holds the landing page's
  // value. Prefer resolving against `window.docsforge.baseUrl` (site root
  // pathname emitted by the template); fall back to site root if unset.
  const url = typeof raw === "string" && raw
    ? new URL(raw, siteRoot()).href
    : "https://unpkg.com/mermaid@13/dist/mermaid.min.js"
  return typeof mermaid === "undefined" || mermaid instanceof Element
    ? watchScript(url)
    : of(undefined)
}

/**
 * Return the site's base pathname (root or subpath like "/docs/").
 *
 * @returns Absolute base URL for resolving site assets
 */
function siteRoot(): string {
  const base = (window as any).docsforge?.baseUrl
  if (typeof base === "string" && base) {
    return new URL(base.endsWith("/") ? base : base + "/", location.origin).href
  }
  return new URL("/", location.origin).href
}

/* ----------------------------------------------------------------------------
 * Functions
 * ------------------------------------------------------------------------- */

/**
 * Mount Mermaid diagram
 *
 * Uses Mermaid 13's native geometry and themes, styled through Material's
 * `--mermaid-*` CSS custom properties (see `_mermaid.scss`). Because v13 SVGs
 * reference `var(--mermaid-*)` instead of embedding a `<style>` block, switching
 * the color palette or accent re-themes rendered diagrams without re-rendering.
 *
 * @param el - Code block element
 *
 * @returns Mermaid diagram component observable
 */
export function mountMermaid(
  el: HTMLElement
): Observable<Component<Mermaid>> {
  el.classList.remove("mermaid") // Hack: mitigate https://bit.ly/3CiN6Du
  mermaid$ ||= fetchScripts()
    .pipe(
      tap(() => mermaid.initialize({
        startOnLoad: false,
        sequence: {
          actorFontSize: "16px", // Hack: mitigate https://bit.ly/3y0NEi3
          messageFontSize: "16px",
          noteFontSize: "16px"
        }
      })),
      map(() => undefined),
      shareReplay(1)
    )

  /* Render diagram */
  mermaid$.subscribe(async () => {
    el.classList.add("mermaid") // Hack: mitigate https://bit.ly/3CiN6Du
    const id = `__mermaid_${sequence++}`

    /* Create host element to replace code block */
    const host = h("div", { class: "mermaid" })
    host.setAttribute("data-processed", "true")
    const text = el.textContent

    /* Render and inject diagram via Mermaid 13's mount() API into a closed
       ShadowRoot — no string-to-HTML sink in the page. */
    const shadow = host.attachShadow({ mode: "closed" })
    try {
      const handle = mermaid.mount(shadow, text, { id })
      await handle.ready
      if (handle.error) throw handle.error

      /* Mermaid 13's mount() keeps resize/DOM observers alive on its handle;
         destroy it when the diagram is removed (e.g. page teardown or
         instant-nav replacement) so no observer keeps the document alive. */
      if (typeof MutationObserver !== "undefined") {
        const observer = new MutationObserver(() => {
          if (!host.isConnected) {
            handle.destroy?.()
            observer.disconnect()
          }
        })
        observer.observe(document.documentElement, { childList: true, subtree: true })
      }

      /* mount() clears its target container, so surface rules come after */
      const style = document.createElement("style")
      style.textContent = MERMAID_SHADOW_CSS
      shadow.appendChild(style)

      /* Replace code block with diagram and bind functions */
      el.replaceWith(host)
    } catch (err) {
      /* Leave the code block in place and report the error — never blank the page */
      console.error(`Mermaid diagram failed to render (${id}):`, err)
    }
  })

  /* Create and return component */
  return mermaid$
    .pipe(
      map(() => ({ ref: el }))
    )
}

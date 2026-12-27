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
  const local = (window as any).docsforge?.mermaidUrl
  const url = typeof local === "string" && local ? local
    : "https://unpkg.com/mermaid@13/dist/mermaid.min.js"
  return typeof mermaid === "undefined" || mermaid instanceof Element
    ? watchScript(url)
    : of(undefined)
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

    /* Render and inject diagram */
    try {
      const { svg, fn } = await mermaid.render(id, text)

      /* Create a shadow root and inject diagram */
      const shadow = host.attachShadow({ mode: "closed" })
      const style = document.createElement("style")
      style.textContent = MERMAID_SHADOW_CSS
      shadow.appendChild(style)
      /* Parse SVG as an XML document and import its root node — avoids
         assigning untrusted strings through innerHTML. */
      const parsed = new DOMParser().parseFromString(svg, "image/svg+xml")
      if (!parsed.querySelector("parsererror") && parsed.documentElement) {
        shadow.appendChild(document.importNode(parsed.documentElement, true))
      }

      /* Replace code block with diagram and bind functions */
      el.replaceWith(host)
      fn?.(shadow)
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

import {
  Observable,
  defer,
  finalize,
  fromEvent,
  map,
  merge,
  switchMap,
  take,
  throwError
} from "rxjs"

import { h } from "~/utilities"

/* ----------------------------------------------------------------------------
 * Functions
 * ------------------------------------------------------------------------- */

/**
 * Create and load a `script` element
 *
 * This function returns an observable that will emit when the script was
 * successfully loaded, or throw an error if it wasn't.
 *
 * @param src - Script URL
 *
 * @returns Script observable
 */
export function watchScript(src: string): Observable<void> {
  // Resolve once against the document's <base> (the fetched page's URL on
  // instant navigation, the current page otherwise) so relative script paths
  // never resolve against a stale location.
  const resolved = (() => {
    try {
      return new URL(src, document.baseURI).href
    } catch {
      return src
    }
  })()
  return defer(() => {
    const script = h("script", { src: resolved })
    document.head.appendChild(script)
    return merge(
      fromEvent(script, "load"),
      fromEvent(script, "error")
        .pipe(
          switchMap(() => (
            throwError(() => new ReferenceError(`Invalid script: ${resolved}`))
          ))
        )
    )
      .pipe(
        map(() => undefined),
        finalize(() => {
          if (script.parentNode) script.parentNode.removeChild(script)
        }),
        take(1)
      )
  })
}

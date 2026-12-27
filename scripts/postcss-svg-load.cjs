// PostCSS plugin resolving SCSS `svg-load("set/name.svg")` calls into inlined
// data:image/svg+xml URLs. Replaces the unmaintained postcss-inline-svg 6.0.0
// (last release 2019) with ~40 lines using the same encoding, without pulling
// htmlparser2 / css-select / domutils into the dependency tree.
const fs = require("fs")
const path = require("path")
const valueParser = require("postcss-value-parser")

const SVG_NS = "http://www.w3.org/2000/svg"

function encodeSvg(code) {
  return code
    .replace(/%/g, "%25")
    .replace(/</g, "%3C")
    .replace(/>/g, "%3E")
    .replace(/&/g, "%26")
    .replace(/#/g, "%23")
    .replace(/{/g, "%7B")
    .replace(/}/g, "%7D")
}

function transformSvg(code) {
  if (!code.includes("xmlns")) {
    code = code.replace(/<svg/g, `<svg xmlns="${SVG_NS}"`)
  }
  code = code.replace(/'/g, "%22").replace(/"/g, "'").replace(/\s+/g, " ").trim()
  return `"data:image/svg+xml;charset=utf-8,${encodeSvg(code)}"`
}

function resolveSvg(url, paths) {
  for (const dir of paths) {
    const full = path.resolve(dir, url)
    if (fs.existsSync(full)) return full
  }
  return null
}

module.exports = (opts = {}) => {
  const paths = opts.paths || ["."]
  return {
    postcssPlugin: "docsforge-svg-load",
    OnceExit(root) {
      root.walkDecls((decl) => {
        if (!decl.value.includes("svg-load(")) return
        const parsed = valueParser(decl.value)
        let changed = false
        parsed.walk((node) => {
          if (node.type === "function" && node.value === "svg-load") {
            const quoted = node.nodes.find((n) => n.type === "string" || n.type === "word")
            if (!quoted) return
            const file = resolveSvg(quoted.value, paths)
            if (!file) return
            node.type = "function"
            node.value = "url"
            node.nodes = [{ type: "word", value: transformSvg(fs.readFileSync(file, "utf8")) }]
            node.unbalanced = undefined
            changed = true
          }
        })
        if (changed) decl.value = valueParser.stringify(parsed.nodes)
      })
    },
  }
}

module.exports.postcss = true

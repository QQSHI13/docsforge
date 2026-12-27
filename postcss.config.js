module.exports = {
  plugins: [
    require("autoprefixer")(),
    // Resolves the SCSS `svg-load("set/name.svg")` calls into inlined
    // data:image/svg+xml URLs (icons live under src/templates/.icons).
    require("./scripts/postcss-svg-load.cjs")({
      paths: ["./src/templates/.icons"],
    }),
  ],
}

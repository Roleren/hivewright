#!/usr/bin/env Rscript
# Draw the layout primitives written by make_architecture.py to a PNG with
# R grid + cairo (for machines without an SVG rasteriser). Not run by hand:
#   Rscript render_architecture.R layout.tsv architecture.png 1600 948
# At res = 72 one "bigpts" is one pixel, so SVG coordinates are used as they
# are; only y is flipped.
suppressPackageStartupMessages(library(grid))
a <- commandArgs(trailingOnly = TRUE)
tsv <- a[1]; out <- a[2]; W <- as.numeric(a[3]); H <- as.numeric(a[4])
d <- read.delim(tsv, quote = "", comment.char = "", stringsAsFactors = FALSE,
                na.strings = "NA", encoding = "UTF-8")

fonts <- c("Inter", "TeX Gyre Heros", "Nimbus Sans", "Helvetica", "Arial")
have <- tryCatch(unique(systemfonts::system_fonts()$family), error = function(e) character())
family <- if (length(have)) c(intersect(fonts, have), "sans")[1] else "TeX Gyre Heros"

px <- function(v) unit(v, "bigpts")
lwd <- function(sw) sw * 96 / 72          # 1 lwd = 1/96 inch
lty <- function(dash) if (isTRUE(dash == 1)) "64" else "solid"
pts <- function(s) {
  m <- do.call(rbind, lapply(strsplit(strsplit(s, ";")[[1]], ","), as.numeric))
  list(x = px(m[, 1]), y = px(H - m[, 2]))
}

png(out, width = W, height = H, res = 72, type = "cairo", bg = "transparent")
grid.newpage()
for (i in seq_len(nrow(d))) {
  p <- d[i, ]
  if (p$k == "rect") {
    grid.roundrect(px(p$x), px(H - p$y - p$h), px(p$w), px(p$h), r = px(p$rx),
                   just = c("left", "bottom"),
                   gp = gpar(fill = p$fill, col = p$stroke, lwd = lwd(p$sw), lty = lty(p$dash)))
  } else if (p$k == "text") {
    grid.text(p$s, px(p$x), px(H - p$y),
              hjust = c(start = 0, middle = 0.5, end = 1)[[p$anchor]], vjust = 0,
              gp = gpar(col = p$fill, fontsize = p$size * 72.27 / 72, fontfamily = family,
                        fontface = if (p$bold == 1) "bold" else "plain"))
  } else if (p$k == "line") {
    q <- pts(p$pts)
    grid.lines(q$x, q$y, gp = gpar(col = p$stroke, lwd = lwd(p$sw), lty = lty(p$dash),
                                   lineend = "butt"))
  } else if (p$k == "poly") {
    q <- pts(p$pts)
    grid.polygon(q$x, q$y, gp = gpar(fill = p$fill, col = NA))
  }
}
invisible(dev.off())

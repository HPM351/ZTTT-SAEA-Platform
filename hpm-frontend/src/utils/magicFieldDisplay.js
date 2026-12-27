// Display-only FLD rendering. Both views use the same diverging color scale.
const neutral = [241, 245, 252], blue = [21, 84, 204], red = [212, 51, 32];
function color(pixels, i, t) {
  const end = t < 0 ? blue : red, f = Math.min(1, Math.abs(t));
  for (let c = 0; c < 3; c++) pixels[i+c] = Math.round(neutral[c] + (end[c] - neutral[c])*f);
  pixels[i+3] = 255;
}

export function fieldTint(t) {
  const rgb = [];
  color(rgb, 0, t);
  return `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;
}

// The coordinates in a MAGIC dump need not be uniformly spaced.
function interval(axis, v) {
  let lo = 0, hi = axis.length - 1;
  if (v < axis[lo] || v > axis[hi]) return -1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >>> 1;
    if (axis[mid] <= v) lo = mid;
    else hi = mid;
  }
  return lo;
}

function mix(a, b, t) {
  if (a === b) return a;
  const v = (1-t)*a + t*b;
  return Math.max(Math.min(a,b), Math.min(Math.max(a,b), v));
}

const turn = 2*Math.PI;
const same = (a,b) => a.length === b.length && a.every((v,i) => v === b[i]);

// Cache only pixel-to-cell lookup and fractions, never interpolated samples.
// All coordinates and bounds are in physical units, even at 2× and 4× zoom.
export function createFieldRaster({ x, y, polar }, view) {
  const { width, height, xmin, xmax, ymin, ymax, radius } = view;
  const nx = x.length, size = width*height, last = y[y.length-1];
  const index = new Int32Array(size).fill(-1);
  const tx = new Float32Array(size), ty = new Float32Array(size);
  // MAGIC can store a rounded copy of the first azimuth one revolution later.
  // Close just that rounding gap, never extend a partially sampled sector.
  const full = Math.abs(last - y[0] - turn) < 1e-5;
  for (let row = 0; row < height; row++) {
    const py = ymax - (row+.5)*(ymax-ymin)/height;
    for (let col = 0; col < width; col++) {
      const px = xmin + (col+.5)*(xmax-xmin)/width;
      let u = px, v = py;
      if (polar) {
        u = Math.sqrt(px*px + py*py);
        if (u > radius) continue;
        const phi = Math.atan2(py, px);
        v = phi + turn*Math.ceil((y[0]-phi)/turn);
        if (full) v = Math.min(v, last);
      }
      const i = interval(x,u), j = interval(y,v);
      if (i < 0 || j < 0) continue;
      const p = row*width + col;
      index[p] = j*nx + i; // Fortran X1 varies fastest.
      tx[p] = (u - x[i]) / (x[i+1] - x[i]);
      ty[p] = (v - y[j]) / (y[j+1] - y[j]);
    }
  }
  return {
    matches(frame, next) {
      return polar === frame.polar && Object.keys(view).every(k => view[k] === next[k])
        && same(x,frame.x) && same(y,frame.y);
    },
    paint(pixels, z, max) {
      for (let p = 0; p < size; p++) {
        const i = index[p];
        if (i < 0) { pixels[p*4+3] = 0; continue; }
        const a = mix(z[i], z[i+1], tx[p]);
        const b = mix(z[i+nx], z[i+nx+1], tx[p]);
        color(pixels, p*4, mix(a,b,ty[p])/max);
      }
    },
  };
}

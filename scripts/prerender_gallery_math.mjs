#!/usr/bin/env node
/**
 * Build-time pre-renderer for DailyPaper Hero Gallery:
 * - Updates gallery.json with calibrated phrase search_query values (5..300 archive hits),
 *   consistent Kolmogorov flow year/source metadata, and pre-rendered KaTeX HTML (latex_html).
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const galleryPath = path.join(__dirname, 'templates', 'gallery.json');
const katexEsmUrl = pathToFileURL(path.join(__dirname, 'templates', 'vendor', 'katex', 'katex-esm.js')).href;

const katexMod = await import(katexEsmUrl);
const katex = katexMod.katex || katexMod.default;
if (!katex?.renderToString) {
    throw new Error('Failed to load katex.renderToString from vendor/katex/katex-esm.js');
}

const QUERY_UPDATES = {
    'hagen-poiseuille': '"Poiseuille"',
    'stokes-sphere': '"Stokes flow"',
    'kelvin-helmholtz': '"Kelvin-Helmholtz"',
    'couette-flow': '"Couette"',
    'blasius-boundary-layer': '"Blasius"',
    'karman-vortex-street': '"vortex shedding"',
    'rayleigh-benard': '"Rayleigh-Benard"',
    'taylor-green-vortex': '"Taylor-Green"',
    'kolmogorov-flow': '"Kolmogorov flow"',
    'sod-shock-tube': '"shock tube"',
    'lid-driven-cavity': '"lid-driven cavity"',
    'turbulent-channel-dns': '"turbulent channel flow"',
    'koopman-operator': '"Koopman"',
    'pod-lumley': '"POD-ROM"',
    'lstm-network': '"LSTM"',
    'dmd-schmid': '"dynamic mode decomposition"',
    'unet-field': '"U-Net"',
    'resnet-euler': '"residual network"',
    'sindy-brunton': '"SINDy"',
    'tbnn-ling': '"tensor basis"',
    'pinn-raissi': '"physics-informed neural network" Navier-Stokes',
    'fno-li': '"Fourier neural operator"',
    'meshgraphnets': '"graph neural network"',
    'deeponet-lu': '"DeepONet"',
    'euler-equations': '"Euler equations"',
    'incompressible-ns': '"incompressible Navier-Stokes equations"',
    'vorticity-transport': '"vorticity equation"',
    'rans-reynolds': '"Reynolds stress" closure',
    'cfl-condition': '"CFL"',
    'kolmogorov-k41': '"energy spectrum"',
    'burgers-equation': '"Burgers equation"',
    'smagorinsky-sgs': '"Smagorinsky"',
    'vof-advection': '"volume of fluid"',
    'level-set-osher': '"level set"',
    'lbm-bgk': '"BGK"',
    'weno-reconstruction': '"WENO"',
};

const items = JSON.parse(fs.readFileSync(galleryPath, 'utf8'));
for (const item of items) {
    if (QUERY_UPDATES[item.id]) {
        item.search_query = QUERY_UPDATES[item.id];
    }
    if (item.id === 'kolmogorov-flow') {
        item.year = 1961;
        item.origin = 'A. N. Kolmogorov, L. D. Meshalkin & Y. G. Sinai';
        item.source = '1959 年 Kolmogorov 在莫斯科动力系统讨论班上提出在双周期环面上施加正弦体积力研究失稳与湍流，1961 年 Meshalkin 与 Sinai 首次发表严格线性稳定性分析。';
    }
    const html = katex.renderToString(String(item.latex || '').trim(), {
        displayMode: true,
        throwOnError: true,
        strict: 'ignore',
    });
    if (html.includes('\u00b7')) {
        throw new Error(`Unexpected U+00B7 middle dot in rendered KaTeX for ${item.id}`);
    }
    item.latex_html = html;
}

fs.writeFileSync(galleryPath, JSON.stringify(items, null, 2) + '\n', 'utf8');
console.log(`Pre-rendered KaTeX HTML and updated queries for ${items.length} gallery items.`);

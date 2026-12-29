'use strict';
// Helpers for admin pages. Everything from the server is shown with textContent and
// createElement only, never parsed as HTML: questions, answers, passages, names and
// notes are untrusted text.

const METRIC_NAMES = {
    faithfulness: 'Faithfulness',
    contextual_recall: 'Contextual recall',
    answer_relevancy: 'Answer relevancy',
    contextual_precision: 'Contextual precision',
};
const metricName = (label) => METRIC_NAMES[label] || label;

const $ = (id) => document.getElementById(id);

// el('td', { class: 'num', text: '3', onclick: f }, [children]). Empty attributes and children are skipped.
function el(tag, attrs, children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = value;
        else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value === true ? '' : value);
    }
    for (const child of [].concat(children || [])) {
        if (child === null || child === undefined || child === false) continue;
        node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
}

function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
}

// The page's message line. `kind` is 'error', 'success' or nothing.
function notice(message, kind) {
    const box = $('notice');
    box.className = 'notice' + (kind ? ' ' + kind : '');
    box.textContent = message;
    box.hidden = !message;
}

// One request as { status, body }. Never throws; status 0 means the server can't be reached.
async function api(method, path, body) {
    const options = { method, credentials: 'same-origin' };
    if (body !== undefined) {
        options.headers = { 'Content-Type': 'application/json' };
        options.body = JSON.stringify(body);
    }
    let response;
    try {
        response = await fetch(path, options);
    } catch (error) {
        return { status: 0, body: { detail: "Can't reach the server. Please try again." } };
    }
    if (response.status === 401) {
        location.replace('/admin/login');
        return { status: 401, body: {} };
    }
    let answer = {};
    try { answer = await response.json(); } catch (error) { answer = {}; }
    return { status: response.status, body: answer };
}

const isNumber = (value) => typeof value === 'number';
const score = (value) => (isNumber(value) ? value.toFixed(2) : '—');

// +0.05, −0.05 or ±0.00, with a real minus sign.
function signed(value, digits) {
    if (!isNumber(value)) return '—';
    const text = Math.abs(value).toFixed(digits ?? 2);
    return (Number(text) === 0 ? '±' : value > 0 ? '+' : '−') + text;
}

function when(iso) {
    if (!iso) return '—';
    const date = new Date(iso);
    return isNaN(date) ? iso : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

// An icon and a word, so a status is never shown by color alone.
function statusMark(kind, label) {
    const icons = { pass: '✓', fail: '✕', muted: '–', error: '!', up: '▲', down: '▼' };
    const css = { pass: 'status-pass', up: 'status-pass', muted: 'status-muted' }[kind] || 'status-fail';
    return el('span', { class: 'status ' + css }, [el('span', { 'aria-hidden': 'true', text: icons[kind] }), label]);
}

function wireSignOut(button) {
    button.addEventListener('click', async () => {
        button.disabled = true;
        const { status, body } = await api('POST', '/admin/logout');
        if (status === 204) { location.replace('/admin/login'); return; }
        notice(body.detail || "Can't sign out right now. Please try again.", 'error');
        button.disabled = false;
    });
}

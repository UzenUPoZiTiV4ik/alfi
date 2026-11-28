// Один рабочий лист на весь запуск. Меняется только видимая группа рисунка.
export const deskSVG = `<svg class="ink-desk" viewBox="0 0 368 184" aria-hidden="true" focusable="false" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <path id="ink-rail-a" d="M125 58h18c30 0 17 37 47 37h30"/>
    <path id="ink-rail-b" d="M124 137h19c31 0 16-42 47-42h30"/>
    <g id="ink-lens" stroke-linecap="round">
      <path d="m9 10 10 11" stroke="#292a2d" stroke-width="6"/>
      <circle r="14" fill="#fff" fill-opacity=".78" stroke="#292a2d" stroke-width="2.4"/>
      <path d="M-9-2a9 9 0 0 1 7-7" fill="none" stroke="#ef3124" stroke-width="2.4"/>
    </g>
  </defs>
  <g fill="none" stroke-linecap="round">
    <g stroke="#c3c1bc" stroke-width="1.4"><use href="#ink-rail-a"/><use href="#ink-rail-b"/></g>
    <g class="ink-flow" stroke="#ef3124" stroke-width="2.4" stroke-dasharray="4 116"><use href="#ink-rail-a"/><use href="#ink-rail-b" stroke-dashoffset="-42"/></g>
  </g>
  <g transform="rotate(-5 83 56)">
    <rect x="36" y="26" width="91" height="62" rx="4" fill="#e6e5e0" stroke="#aaa9a5"/>
    <rect x="32" y="22" width="91" height="62" rx="4" fill="white" stroke="#767774"/>
    <path d="M42 38h48" stroke="#585a57" stroke-width="4"/>
    <path d="M42 49h70" stroke="#cccac5"/><rect x="42" y="56" width="21" height="16" rx="1.5" fill="#fce1da"/>
    <path d="m43 69 6-7 5 3 5-6 3 2" fill="none" stroke="#d53429" stroke-width="1.5"/>
    <path d="M69 57h41m-41 6h31m-31 6h37" stroke="#9b9b97" stroke-width="2"/>
  </g>
  <g transform="rotate(3 81 135)">
    <path d="M35 120v-8q0-3 3-3h29l6 7h47q4 0 4 4v33q0 4-4 4H39q-4 0-4-4Z" fill="#d9d8d3" stroke="#93948f"/>
    <rect x="33" y="119" width="93" height="39" rx="4" fill="#fff" stroke="#767774"/>
    <g transform="translate(43 129)" fill="none" stroke="#d73126" stroke-width="1.6"><path d="M1 18V4h11v14m0-10h6v10M-1 18h21M4 8h5m-5 4h5"/></g>
    <path d="M70 135h41m-41 7h28" stroke="#9b9b97" stroke-width="2"/>
  </g>
  <g transform="rotate(2 271 93)">
    <path d="M217 23h106l12 13v126q0 4-4 4H217q-4 0-4-4V27q0-4 4-4Z" fill="#deddd7" stroke="#aaa9a4"/>
    <path d="M212 19h103l14 14v126q0 4-4 4H212q-4 0-4-4V23q0-4 4-4Z" fill="#fff" stroke="#585a57"/>
    <path d="M315 19v14h14" fill="#efeee9" stroke="#93948f"/>
    <path d="M220 34h15" stroke="#ef3124" stroke-width="4"/><path d="M220 49h59" stroke="#585a57" stroke-width="4"/>
    <path d="M220 61h95m-95 85h95" stroke="#deded9"/>
    <g data-ink="0">
      <path d="M222 78h66m-66 10h83m-83 15h74m-74 10h47" class="ink-lines"/>
      <g transform="translate(262 96)"><g class="ink-examine"><use href="#ink-lens"/></g></g>
    </g>
    <g data-ink="1">
      <path d="M228 78v48" stroke="#d6d6d0" stroke-width="2"/>
      <path d="M243 78h54m-54 24h65m-65 24h41" class="ink-lines"/>
      <g fill="#fff" stroke="#cc382d" stroke-width="2"><circle cx="228" cy="78" r="4"/><circle cx="228" cy="102" r="4"/><circle cx="228" cy="126" r="4"/></g>
      <circle class="ink-follow" cx="228" cy="78" r="2.3" fill="#cc382d"/>
    </g>
    <g data-ink="2">
      <rect x="237" y="73" width="71" height="40" rx="3" fill="#f3f2ee" stroke="#aaa9a5"/>
      <rect x="231" y="81" width="71" height="40" rx="3" fill="#fff" stroke="#aaa9a5"/>
      <g class="ink-file"><rect x="224" y="89" width="71" height="40" rx="3" fill="#fce5df" stroke="#cc6558"/>
        <path d="M235 105h31m-31 9h45" fill="none" stroke="#9a443a" stroke-width="2.5"/></g>
    </g>
    <g data-ink="3">
      <path d="M222 78h65m-65 11h83m-83 11h53" class="ink-lines"/>
      <path d="M222 119h51" stroke="#ef3124" stroke-width="3" class="ink-write"/>
      <g transform="translate(222 119)"><g class="ink-pen"><path d="m0 0 2-9 24-24 7 7L9-2Z" fill="#f15a49" stroke="#712d28"/><path d="m2-9 7 7-9 2Z" fill="#292a2d"/><path d="m24-31 6 6" stroke="#fff" stroke-width="2"/></g></g>
    </g>
    <g data-ink="4">
      <path d="M236 78h64m-64 19h48m-48 19h60" class="ink-lines"/>
      <path d="m220 77 3 3 6-7m-9 23 3 3 6-7" fill="none" stroke="#56635a" stroke-width="2"/>
      <g transform="translate(273 111)"><g class="ink-examine"><use href="#ink-lens"/></g></g>
    </g>
    <g data-ink="5"><path d="M222 78h65m-65 11h83m-83 11h53" class="ink-lines"/><path d="m224 122 7 7 17-20" fill="none" stroke="#444c45" stroke-width="3"/></g>
    <path d="M220 153h12m3 0h4m3 0h6" stroke="#b9b9b4"/>
  </g>
</svg>`;

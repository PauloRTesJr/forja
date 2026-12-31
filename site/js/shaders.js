// GLSL for the scroll scene. Everything 3D shares one convention: a point is turned into camera
// space around the robot's middle, projected from DISTANCE away, then placed on the canvas by
// `u_place` (pixels per unit as clip scale, and an offset), so CSS and WebGL agree on positions.

const HEAD = `#version 300 es
precision highp float;
precision highp int;
`

const NOISE = `
float hash(vec2 p){ p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
float noise(vec2 p){
  vec2 i = floor(p), f = fract(p); f = f*f*(3.-2.*f);
  return mix(mix(hash(i), hash(i+vec2(1,0)), f.x), mix(hash(i+vec2(0,1)), hash(i+vec2(1,1)), f.x), f.y);
}
float fbm(vec2 p){ return noise(p)*.5 + noise(p*2.03+7.1)*.3 + noise(p*4.1+3.7)*.2; }
`

const PROJECT = `
const float DISTANCE = 9.;
uniform vec4 u_place;
vec4 project(vec3 c){
  float w = (DISTANCE - c.z) / DISTANCE;
  return vec4(c.xy * u_place.xy + u_place.zw * w, (-c.z / 5.) * w, w);
}
`

export const SCREEN_VS = `${HEAD}
out vec2 v_uv;
void main(){
  v_uv = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  gl_Position = vec4(v_uv * 2. - 1., 0., 1.);
}`

// ── The two paintings. Each has a map: depth, fire that rises, lava that falls. ──
export const PAINTING_FS = `${HEAD}${NOISE}
in vec2 v_uv; out vec4 color;
uniform vec2 u_res; uniform float u_time, u_hall, u_flash, u_kindle, u_px;
uniform vec2 u_mouse, u_strike;
uniform vec4 u_rectA, u_rectB;
uniform sampler2D u_a, u_aMap, u_b, u_bMap;
const vec3 GROUND = vec3(.055, .067, .086);

vec3 painting(sampler2D art, sampler2D map, vec4 rect, vec2 px, float amount, out float heat){
  vec2 uv = (px - rect.xy) / rect.zw;
  // Parallax: walk to the depth actually seen after the shift.
  vec2 lean = u_mouse * vec2(.013, .009) * amount;
  float d = textureLod(map, uv, 0.).r;
  d = textureLod(map, uv + lean * (d - .5), 0.).r;
  uv += lean * (d - .5);
  vec3 m = textureLod(map, uv, 0.).rgb;
  float t = u_time;
  // Fire climbs through two octaves of noise; the air above it shivers.
  vec2 rise = vec2(uv.x * 26., uv.y * 17. + t * 1.15);
  vec2 lick = vec2(fbm(rise) - .5, fbm(rise + 19.3) - .5);
  float air = smoothstep(.0, .5, textureLod(map, uv + vec2(0., .05), 4.).g);
  vec2 q = uv + lick * vec2(.013, .034) * m.g + vec2(sin(uv.y * 190. + t * 5.) * .0007 * air, 0.);
  // Lava slides down in two overlapping phases, so the seam of one hides under the other.
  float p0 = fract(t * .33), p1 = fract(t * .33 + .5);
  vec2 wob = vec2((noise(vec2(uv.y * 40. - t * 1.5, uv.x * 60.)) - .5) * .003, 0.);
  vec3 c = texture(art, q).rgb;
  vec3 l0 = texture(art, uv + wob - vec2(0., (p0 - .5) * .034)).rgb;
  vec3 l1 = texture(art, uv + wob - vec2(0., (p1 - .5) * .034)).rgb;
  c = mix(c, mix(l0, l1, abs(p0 - .5) * 2.), smoothstep(.05, .7, m.b));
  float flicker = .92 + .16 * noise(vec2(t * 3.1, 2.)) + .1 * noise(vec2(t * 9., 5.));
  heat = m.g + m.b;
  c *= mix(1., flicker, clamp(heat * 1.4, 0., 1.));
  c += c * vec3(1., .62, .25) * m.b * .22 * noise(vec2(uv.x * 70., uv.y * 26. - t * 2.3));
  // Outside the painting is the page's own ground.
  vec2 edge = smoothstep(vec2(0.), vec2(.02, .004), uv) * smoothstep(vec2(0.), vec2(.02, .16), 1. - uv);
  return mix(GROUND, c, edge.x * edge.y);
}

void main(){
  vec2 px = vec2(v_uv.x, 1. - v_uv.y) * u_res;
  float ha = 0., hb = 0.;
  vec3 c = vec3(0.);
  if (u_hall < 1.) {
    vec3 a = painting(u_a, u_aMap, u_rectA, px, 1., ha);
    a *= mix(vec3(.1, .13, .17), vec3(1.), u_kindle) ;
    float r = length((px - u_strike) * vec2(1., 1.25)) / (u_rectA.w * .5);
    a += (a * vec3(2.1, 1.35, .7) + vec3(.09, .035, .008)) * u_flash * exp(-r * r * 3.2);
    c = a;
  }
  if (u_hall > 0.) {
    vec3 b = painting(u_b, u_bMap, u_rectB, px, 1.15, hb);
    float r = length((px - u_strike) * vec2(1., 1.1)) / u_res.y;
    b += (b * vec3(4., 2.4, 1.1) + vec3(.13, .05, .012)) * u_flash * exp(-r * r * 4.);
    c = mix(c, b, u_hall);
  }
  color = vec4(c, 1.);
}`

// ── The robot ──
export const ROBOT_VS = `${HEAD}${PROJECT}
layout(location=0) in vec3 a_pos;
layout(location=1) in vec3 a_nrm;
layout(location=2) in vec4 a_col;
layout(location=3) in vec4 a_misc;
uniform mat3 u_turn, u_tilt; uniform mat4 u_light;
uniform vec4 u_arm;   /* pitch, lean, hop, squash */
uniform float u_flat, u_raw, u_drop, u_time, u_blink;
uniform bool u_shadowPass;
out vec3 v_cam, v_obj, v_nrm, v_bary, v_shadow;
out vec4 v_col; flat out vec3 v_mat; out float v_ao;
vec3 pitch(vec3 p, float a){ float s = sin(a), c = cos(a); return vec3(p.x, p.y*c - p.z*s, p.y*s + p.z*c); }
void main(){
  float group = floor(a_misc.x * 255. + .5);
  vec3 p = a_pos, n = a_nrm;
  if (group == 1.) { p = pitch(p - vec3(.64, 1.36, 0.), u_arm.x) + vec3(.64, 1.36, 0.); n = pitch(n, u_arm.x); }
  if (group == 2.) {
    float k = a_col.a; // each fragment carries its own delay
    float fall = clamp(u_drop * 1.5 - k * .5, 0., 1.);
    p.y += sin(u_time * 1.3 + k * 20.) * .04 - fall * fall * 4.6;
  } else {
    if (group == 3.) p.y = 1.975 + (p.y - 1.975) * u_blink;
    // The generated mesh comes out lumpy: a smooth field moves every copy of a point the same way.
    p += u_raw * .028 * vec3(sin(a_pos.y*13. + a_pos.z*9.), sin(a_pos.x*11. + a_pos.z*15. + 1.7), sin(a_pos.y*12. + a_pos.x*14. + 4.1));
    n = normalize(n + u_raw * .34 * vec3(cos(a_pos.y*13. + a_pos.z*9.), cos(a_pos.x*11. + a_pos.z*15. + 1.7), cos(a_pos.y*12. + a_pos.x*14. + 4.1)));
    float upper = smoothstep(.35, .9, a_pos.y);
    p = mix(p, pitch(p - vec3(0., .4, 0.), u_arm.y) + vec3(0., .4, 0.), upper);
    n = normalize(mix(n, pitch(n, u_arm.y), upper));
    p.y *= 1. - u_arm.w; p.xz *= 1. + u_arm.w * .5;
    p.y += u_arm.z;
  }
  vec3 cam = u_turn * (p - vec3(0., 1.5, 0.));
  v_cam = cam; v_obj = p; v_nrm = u_turn * n;
  v_col = a_col; v_mat = a_misc.yzw; v_ao = a_misc.w;
  int corner = gl_VertexID % 3;
  v_bary = vec3(corner == 0, corner == 1, corner == 2);
  vec4 l = u_light * vec4(cam, 1.);
  v_shadow = l.xyz * .5 + .5;
  if (u_shadowPass) { gl_Position = l; return; }
  // A picture is the same view pressed flat, then tilted like the card it is printed on.
  vec3 seen = u_tilt * vec3(cam.xy * mix(1., DISTANCE / (DISTANCE - cam.z), u_flat), cam.z * mix(1., .012, u_flat));
  gl_Position = project(seen);
}`

export const SHADOW_FS = `${HEAD} void main(){}`

export const ROBOT_FS = `${HEAD}${NOISE}
in vec3 v_cam, v_obj, v_nrm, v_bary, v_shadow;
in vec4 v_col; flat in vec3 v_mat; in float v_ao;
out vec4 color;
uniform highp sampler2DShadow u_shadow;
uniform float u_time, u_heat, u_paint, u_normals, u_final, u_photo, u_wire, u_env, u_flash, u_lit, u_seam;
uniform vec2 u_clip; uniform vec3 u_wireColor;
vec3 lin(vec3 c){ return c * c * (c * .305 + .682) + c * .0125; }
vec3 film(vec3 x){ x *= .62; return pow(clamp((x*(2.51*x+.03))/(x*(2.43*x+.59)+.14), 0., 1.), vec3(1./2.2)); }

float shadow(vec3 n){
  vec3 s = v_shadow; float sum = 0.;
  s.z -= .0035 + .004 * (1. - max(n.z, 0.));
  for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) sum += texture(u_shadow, s + vec3(x, y, 0.) * .0016);
  return sum / 9.;
}
/* What polished metal would mirror: a bright band of doorway light over a dark floor. */
vec3 room(vec3 r, float env){
  float up = r.y * .5 + .5;
  vec3 cool = mix(vec3(.05,.05,.055), vec3(.62,.66,.72), smoothstep(.35, .95, up)) + vec3(1.1,1.,.9) * smoothstep(.05,.0,abs(r.y-.32)-.12) * .5;
  vec3 warm = mix(vec3(.5,.16,.03), vec3(.05,.22,.25), smoothstep(.3, .95, up)) + vec3(1.5,.55,.12) * smoothstep(.25,.0,abs(r.y-.02)) * .9;
  return mix(cool, warm, env);
}
vec3 lamp(vec3 l, vec3 tint, vec3 n, vec3 v, vec3 base, float gloss, float metal){
  float d = max(dot(n, l), 0.);
  float h = max(dot(n, normalize(l + v)), 0.);
  float power = mix(8., 120., gloss * gloss);
  vec3 spec = mix(vec3(.05), base, metal) * pow(h, power) * (power + 8.) * .05;
  return tint * d * (base * (1. - metal * .85) + spec);
}
vec3 light(vec3 n, vec3 base, float gloss, float metal, float ao, float sh){
  vec3 v = normalize(vec3(-v_cam.xy * .1, 1.));
  vec3 neutral =
      lamp(normalize(vec3(-.5,.72,.62)), vec3(1.,.95,.88) * 2.5 * sh, n, v, base, gloss, metal)
    + lamp(normalize(vec3(.85,.1,.42)), vec3(.42,.55,.72) * .75, n, v, base, gloss, metal)
    + lamp(normalize(vec3(.35,.45,-.8)), vec3(1.,.66,.36) * 1.5, n, v, base, gloss, metal)
    + base * mix(vec3(.19,.14,.11), vec3(.4,.43,.48), n.y*.5+.5) * ao * (1. - metal * .6);
  vec3 fire =
      lamp(normalize(vec3(-.4,.55,.75)), vec3(1.,.82,.64) * .95 * sh, n, v, base, gloss, metal)
    + lamp(normalize(vec3(-.9,.05,-.25)), vec3(1.,.42,.1) * 3.2, n, v, base, gloss, metal)
    + lamp(normalize(vec3(.9,.0,-.2)), vec3(1.,.46,.12) * 3.6, n, v, base, gloss, metal)
    + lamp(normalize(vec3(.1,.95,-.2)), vec3(.2,.75,.8) * .9, n, v, base, gloss, metal)
    + lamp(normalize(vec3(.55,-.25,.7)), vec3(1.,.5,.16) * (1.1 + u_flash * 6.), n, v, base, gloss, metal)
    + base * mix(vec3(.34,.13,.05), vec3(.09,.17,.2), n.y*.5+.5) * ao * (1. - metal * .6);
  vec3 c = mix(neutral, fire, u_env);
  c += room(reflect(-v, n), u_env) * mix(vec3(.02), base, metal) * mix(.35, 1., gloss) * ao * (metal * .8 + .12);
  float rim = pow(1. - max(dot(n, v), 0.), 3.);
  c += rim * mix(vec3(.16,.19,.23), vec3(1.1,.42,.1), u_env) * ao * .55;
  return c * (1. + u_flash * vec3(.9,.6,.3));
}
vec3 glow(float h){
  return vec3(smoothstep(0.,.5,h)*1.9, pow(smoothstep(.1,1.2,h),2.)*.62, pow(smoothstep(.55,1.3,h),3.)*.12);
}
void main(){
  if (v_obj.y < u_clip.x || v_obj.y > u_clip.y) discard;
  vec3 facet = normalize(cross(dFdx(v_cam), dFdy(v_cam)));
  if (facet.z < 0.) facet = -facet;
  vec3 smoothN = normalize(v_nrm);
  if (dot(smoothN, facet) < 0.) smoothN = -smoothN;
  float y = v_obj.y;
  float done = max(step(y, u_final), u_photo);
  float painted = max(step(y, u_paint), u_photo);
  float grain = noise(v_obj.xy * 60.) * .5 + noise(v_obj.zy * 90.) * .5;

  vec3 base = lin(v_col.rgb);
  float gloss = v_col.a, metal = v_mat.x, emissive = v_mat.y;
  vec3 clay = vec3(.135,.14,.155);
  base = mix(clay, base, painted);
  gloss = mix(.42, gloss, painted); metal *= painted; emissive *= painted;
  gloss *= mix(1., .82 + .3 * grain, done);
  base *= mix(1., .93 + .12 * grain, painted);
  vec3 n = normalize(mix(facet, smoothN, max(done, u_photo)));
  if (u_heat > 0.) n = normalize(mix(n, smoothN, u_heat));
  float ao = mix(.55 + .45 * v_ao, v_ao, done);
  float sh = mix(1., shadow(n), u_lit);
  vec3 c = light(n, base, gloss, metal, ao, sh);
  c += lin(v_col.rgb) * emissive * mix(.35, .9, u_env);

  // The baked normals: how far the smooth surface leans away from the facet under it.
  if (y < u_normals && done < .5) {
    vec3 t = normalize(cross(abs(facet.y) > .9 ? vec3(1,0,0) : vec3(0,1,0), facet));
    vec3 b = cross(facet, t);
    vec3 m = normalize(vec3(dot(smoothN, t) * 1.9, dot(smoothN, b) * 1.9, dot(smoothN, facet)));
    c = lin(m * .5 + .5) * (.62 + .5 * v_ao);
  }

  // Fresh from the shape model the metal is still hot, and thin edges cool first.
  if (u_heat > 0.) {
    float crust = fbm(v_obj.xy * 4.5 + v_obj.z * 3. + vec2(0., -u_time * .12));
    float h = clamp(u_heat * 1.3 - crust * .8 * (1.25 - u_heat * .6) - pow(1. - max(n.z, 0.), 2.) * .34, 0., 1.05);
    float relief = (.42 + .58 * max(dot(n, normalize(vec3(-.4, .55, .7))), 0.)) * (.35 + .65 * v_ao);
    c = mix(c, c * vec3(.3,.22,.2), clamp(u_heat * 1.6, 0., 1.)) + glow(h) * relief;
  }
  // A seam of light where one state of the mesh gives way to the next.
  float seam = 0.;
  if (u_seam > 0.) {
    float w = .012;
    seam = exp(-abs(y - u_paint) / w * .5) + exp(-abs(y - u_normals) / w * .5) + exp(-abs(y - u_final) / w * .5)
         + exp(-abs(y - u_clip.x) / w * .5) + exp(-abs(y - u_clip.y) / w * .5);
    c += vec3(2.4, 1.1, .3) * min(seam, 1.) * u_seam;
  }
  vec3 o = film(c);
  if (u_wire > 0.) {
    vec3 f = fwidth(v_bary) * 1.15;
    vec3 e = smoothstep(vec3(0.), f, v_bary);
    float line = 1. - min(min(e.x, e.y), e.z);
    float crowd = clamp(1.6 - max(f.x, max(f.y, f.z)) * 1.7, 0.2, 1.);
    o = mix(o, u_wireColor, line * u_wire * crowd);
  }
  color = vec4(o, 1.);
}`

// ── Flat things in the scene: the picture's card, its crop marks, the turntable ──
export const PLANE_VS = `${HEAD}${PROJECT}
uniform mat3 u_tilt; uniform vec3 u_size; uniform mat4 u_light;
out vec2 v_p; out vec3 v_shadow;
void main(){
  vec2 q = vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2. - 1.;
  v_p = q * u_size.xy;
  /* u_size.z > 0 stands the plane up behind the robot; otherwise it lies under its feet. */
  vec3 c = u_size.z > 0. ? u_tilt * vec3(v_p, -.05) : u_tilt * vec3(v_p.x, -1.5, v_p.y);
  v_shadow = (u_light * vec4(c, 1.)).xyz * .5 + .5;
  gl_Position = project(c);
}`

export const CARD_FS = `${HEAD}${NOISE}
in vec2 v_p; out vec4 color;
uniform float u_cut, u_alpha, u_frame, u_frameAlpha, u_time, u_heat;
uniform vec2 u_foot;
float rect(vec2 p, vec2 b, float r){ vec2 q = abs(p) - b + r; return length(max(q, 0.)) + min(max(q.x, q.y), 0.) - r; }
void main(){
  float aa = fwidth(v_p.x) * 1.2;
  vec4 o = vec4(0.);
  // The photograph: a grey studio sweep with a soft contact shadow.
  float d = rect(v_p, vec2(1.72), .1);
  float inside = 1. - smoothstep(-aa, aa, d);
  vec3 grey = mix(vec3(.50,.50,.49), vec3(.70,.70,.68), smoothstep(-1.7, 1.4, v_p.y + v_p.x * -.25));
  float blob = exp(-dot((v_p - u_foot) * vec2(1.25, 5.), (v_p - u_foot) * vec2(1.25, 5.)));
  grey *= 1. - .42 * blob;
  float burn = fbm(v_p * 2.6 + 4.) * .75 + .25 * (1. - length(v_p) / 2.5);
  float left = burn - (1. - u_cut) * 1.12 + .06;
  float keep = 1. - smoothstep(-.01, .01, left);
  float ember = exp(-abs(left) * 26.) * step(.001, u_cut) * step(u_cut, .999);
  float char_ = exp(-max(-left, 0.) * 9.) * step(.001, u_cut);
  grey *= 1. - .75 * char_;
  float a = inside * keep * u_alpha;
  o = vec4(grey * a, a);
  float e = ember * inside * u_alpha;
  o.rgb += vec3(1., .52, .14) * e * 1.3; o.a = max(o.a, e * .8);
  // Crop marks close on the subject.
  if (u_frameAlpha > 0.) {
    float s = mix(2.12, 1.66, u_frame);
    vec2 q = abs(v_p);
    float side = abs(max(q.x, q.y) - s);
    float corner = step(s - .34, min(q.x, q.y));
    float line = (1. - smoothstep(.012, .012 + aa * 1.5, side)) * corner * step(max(q.x, q.y), s + .05);
    float hair = (1. - smoothstep(.0, aa * 1.2, abs(max(q.x, q.y) - s))) * .35;
    vec2 third = abs(q - s / 3.);
    float grid = (1. - smoothstep(0., aa * 1.1, min(third.x, third.y))) * step(max(q.x, q.y), s) * .16 * u_frame;
    float m = max(max(line, hair), grid) * u_frameAlpha;
    o = o * (1. - m) + vec4(vec3(1., .78, .45) * m, m);
  }
  if (o.a < .004) discard;
  color = o;
}`

export const DAIS_FS = `${HEAD}
in vec2 v_p; in vec3 v_shadow; out vec4 color;
uniform highp sampler2DShadow u_shadow;
uniform float u_alpha, u_heat, u_stage, u_time, u_flash;
float ring(float r, float at, float w, float aa){ return 1. - smoothstep(w, w + aa, abs(r - at)); }
void main(){
  float r = length(v_p), aa = fwidth(r) * 1.2, a = atan(v_p.x, v_p.y);
  float disk = 1. - smoothstep(1.78 - aa, 1.78, r);
  float light = .55 + .45 * smoothstep(1.8, -1.8, v_p.y - v_p.x * -.4);
  vec3 c = mix(vec3(.085,.095,.115), vec3(.13,.14,.165), light) * (.9 + .1 * sin(r * 90.));
  vec3 brass = mix(vec3(.45,.29,.14), vec3(.95,.72,.42), light);
  c = mix(c, brass, max(ring(r, 1.72, .022, aa), max(ring(r, 1.3, .007, aa), ring(r, 1.18, .004, aa) * .6)));
  /* Eight studs, one per stage, light up as the job passes them. */
  float k = a / 6.2831853 * 8.; float id = mod(floor(k + .5), 8.);
  vec2 stud = vec2((fract(k + .5) - .5) * 6.2831853 / 8. * 1.51, r - 1.51);
  float dia = 1. - smoothstep(.075, .075 + aa * 2., abs(stud.x) + abs(stud.y));
  float on = clamp(u_stage - id, 0., 1.);
  c = mix(c, mix(vec3(.2,.17,.15), vec3(1.,.66,.26), on), dia);
  float sum = 0.;
  for (int y = -2; y <= 2; y++) for (int x = -2; x <= 2; x++) sum += texture(u_shadow, v_shadow + vec3(float(x) * .003, float(y) * .003, -.004));
  c *= mix(.3, 1., sum / 25.);
  float near = exp(-r * r * 1.5);
  c *= 1. - near * .45 * (1. - u_heat);
  c += vec3(1., .36, .07) * (u_heat * .75 + u_flash * .6) * exp(-r * r * .9);
  float alpha = disk * u_alpha;
  color = vec4(c * alpha, alpha);
}`

export const SHADOW_BLOB_FS = `${HEAD}
in vec2 v_p; in vec3 v_shadow; out vec4 color; uniform float u_alpha;
void main(){ float d = dot(v_p * vec2(1.15, 1.7), v_p * vec2(1.15, 1.7)); color = vec4(0., 0., 0., exp(-d * 1.6) * u_alpha); }`

// ── Embers in the air, sparks from a blow, and the ring a blow sends out ──
export const SPARK_VS = `${HEAD}
uniform vec2 u_res; uniform float u_time, u_px, u_amount, u_scroll;
uniform vec4 u_burst; /* x, y, age, power; power 0 means embers */
uniform vec2 u_mouse;
out vec2 v_q; out vec4 v_tint;
float h(float n){ return fract(sin(n * 91.345 + 3.1) * 47453.5453); }
void main(){
  vec2 q = vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2. - 1.;
  float id = float(gl_InstanceID);
  float a = h(id), b = h(id + 57.), c = h(id + 113.), d = h(id + 211.);
  vec2 at, dir = vec2(0., 1.); float size, stretch = 1., fade;
  if (u_burst.w == 0.) {
    float near = c * c;
    float life = fract(u_time * mix(.035, .11, near) + a);
    float sway = sin(u_time * (.5 + b) + id) * 26. + sin(u_time * .23 + id * 2.) * 40.;
    at = vec2(b * u_res.x + (sway + life * 60. * (d - .5)) * u_px + u_mouse.x * near * 40. * u_px, (1.06 - life * 1.16) * u_res.y);
    at.y = mod(at.y - u_scroll * near * u_res.y * .8 + u_res.y * .06, u_res.y * 1.12) - u_res.y * .06;
    size = mix(.9, 2.9, near) * u_px;
    fade = smoothstep(0., .12, life) * smoothstep(1., .55, life) * (.45 + .55 * sin(u_time * (3. + 5. * d) + id) * .5 + .25) * step(d, u_amount);
    v_tint = vec4(mix(vec3(1.,.42,.1), vec3(1.,.8,.45), c), fade);
  } else if (gl_InstanceID == 0) {
    float age = u_burst.z;
    at = u_burst.xy; size = (30. + 620. * (1. - exp(-age * 5.))) * u_px * u_burst.w; fade = exp(-age * 5.5) * .55;
    v_tint = vec4(-1., 0., 0., fade);
  } else {
    float age = u_burst.z, life = mix(.35, 1.25, b * b);
    float angle = mix(-1.45, 1.45, a) + (d - .5) * .3;
    float speed = mix(180., 1150., c * c) * u_burst.w;
    vec2 v = vec2(sin(angle), -cos(angle)) * speed;
    float k = 2.6, e = exp(-k * age);
    at = u_burst.xy + (v * (1. - e) / k + vec2(0., 620.) * age * age * .5) * u_px;
    vec2 now = v * e + vec2(0., 620.) * age;
    dir = normalize(now); stretch = 1. + length(now) * .011;
    size = mix(.8, 2.2, d) * u_px * (1. - .5 * age / life);
    fade = step(age, life) * (1. - smoothstep(.45, 1., age / life));
    v_tint = vec4(mix(vec3(1.,.86,.55), vec3(1.,.4,.08), smoothstep(0., .8, age / life)), fade);
  }
  vec2 off = gl_InstanceID == 0 && u_burst.w > 0. ? q * size : (dir * q.y * stretch + vec2(-dir.y, dir.x) * q.x) * size * 2.;
  vec2 p = (at + off) / u_res * 2. - 1.;
  v_q = q;
  gl_Position = fade > 0. ? vec4(p.x, -p.y, 0., 1.) : vec4(2., 2., 2., 1.);
}`
export const SPARK_FS = `${HEAD}
in vec2 v_q; in vec4 v_tint; out vec4 color;
void main(){
  float r = length(v_q);
  if (v_tint.x < 0.) {
    float ring = exp(-pow((r - .86) * 13., 2.)) + .3 * exp(-r * r * 5.);
    color = vec4(vec3(1., .55, .18) * ring * v_tint.a, 0.);
  } else color = vec4(v_tint.rgb * v_tint.a * (smoothstep(1., .1, r)), 0.);
}`

// ── Bloom and the final frame ──
export const BRIGHT_FS = `${HEAD}
in vec2 v_uv; out vec4 color; uniform sampler2D u_src; uniform vec2 u_texel;
vec3 hot(vec2 uv){ vec3 c = texture(u_src, uv).rgb; return c * max(c.r - .5, 0.) * 2. * smoothstep(.12, .5, c.r - c.b); }
void main(){ color = vec4((hot(v_uv + u_texel) + hot(v_uv - u_texel) + hot(v_uv + u_texel * vec2(1,-1)) + hot(v_uv + u_texel * vec2(-1,1))) * .25, 1.); }`
export const BLUR_FS = `${HEAD}
in vec2 v_uv; out vec4 color; uniform sampler2D u_src; uniform vec2 u_texel;
void main(){
  vec3 c = texture(u_src, v_uv).rgb * .227;
  c += (texture(u_src, v_uv + u_texel * 1.385).rgb + texture(u_src, v_uv - u_texel * 1.385).rgb) * .316;
  c += (texture(u_src, v_uv + u_texel * 3.231).rgb + texture(u_src, v_uv - u_texel * 3.231).rgb) * .0703;
  color = vec4(c, 1.);
}`
export const FINAL_FS = `${HEAD}${NOISE}
in vec2 v_uv; out vec4 color;
uniform sampler2D u_src, u_near, u_far; uniform vec2 u_res; uniform float u_time, u_bloom;
void main(){
  vec3 c = texture(u_src, v_uv).rgb;
  vec3 g = texture(u_near, v_uv).rgb * .55 + texture(u_far, v_uv).rgb * .8;
  c = 1. - (1. - c) * (1. - min(g * u_bloom, 1.));
  c += (hash(v_uv * u_res + fract(u_time) * 91.) - .5) * .022;
  color = vec4(c, 1.);
}`

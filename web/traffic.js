"use strict";
/*
 * Traffic Protocol — in-browser simulation (miniature of CONTRACT.md).
 *
 * One junction, four vehicle approaches (N/E/S/W) plus a pedestrian phase.
 * Phases NS / EW / PED; switching pays 2 yellow ticks where nobody
 * discharges. Demand is a seeded trace generated once per (scenario, seed)
 * and replayed identically across all three policies — the policy is the
 * only variable. Bench numbers in the repository are authoritative.
 *
 * Policies genuinely differ in their decision rule (see desiredPhase):
 *   fifo        — serve the phase of the oldest waiting vehicle/pedestrian
 *   round_robin — fixed splits NS 12 / EW 12 / PED 6 regardless of queues
 *   adaptive    — queue-weighted, skips empty phases, extends while
 *                 discharging, ped guard (max ped wait), emergency
 *                 preemption, platoon offset in the platoon scenario
 */
(function () {
  var APPROACHES = ["N", "E", "S", "W"];
  var PHASE_OF = { N: "NS", S: "NS", E: "EW", W: "EW", PED: "PED" };
  var PHASE_APPROACHES = { NS: ["N", "S"], EW: ["E", "W"], PED: [] };
  var PHASE_WORDS = {
    NS: "NS green — North + South traffic",
    EW: "EW green — East + West traffic",
    PED: "PED green — pedestrians crossing, all vehicles stopped"
  };
  var HORIZON = 1200;          // ticks of demand in one trace
  var COMPARE_TICKS = 400;     // headless comparison horizon
  var STORAGE = 16;            // finite approach storage (spillback)
  var YELLOW_TICKS = 2;        // lost time per switch
  var MIN_GREEN = 4;
  var MAX_GREEN_ADAPTIVE = 20;
  var PED_GUARD_WAIT = 24;     // adaptive: guaranteed max ped wait trigger
  var PED_DISCHARGE = 3;       // pedestrians per PED tick
  var FREE_FLOW = 2;           // delay convention, ticks
  var RR_SPLITS = { NS: 12, EW: 12, PED: 6 };
  var RR_ORDER = ["NS", "EW", "PED"];

  /* ---------- seeded RNG + demand trace ---------- */
  function hashSeed(str) {
    var h = 2166136261;
    for (var i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }
  function mulberry32(seed) {
    var a = seed >>> 0;
    return function () {
      a = (a + 0x6d2b79f5) >>> 0;
      var t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function poisson(rng, lambda) {
    if (lambda <= 0) return 0;
    var limit = Math.exp(-lambda), k = 0, p = 1;
    do { k++; p *= rng(); } while (p > limit);
    return k - 1;
  }

  // Arrival rates (vehicles/tick/approach, peds/tick). Platoon is periodic:
  // an upstream signal releases an NS platoon for 8 of every 40 ticks.
  var SCENARIOS = {
    balanced:         { N: 0.22, E: 0.22, S: 0.22, W: 0.22, ped: 0.10 },
    rush_hour:        { N: 0.42, E: 0.10, S: 0.42, W: 0.10, ped: 0.05 },
    side_street:      { N: 0.09, E: 0.40, S: 0.09, W: 0.40, ped: 0.07 },
    pedestrian_heavy: { N: 0.16, E: 0.16, S: 0.16, W: 0.16, ped: 0.70 },
    platoon:          { N: 0.04, E: 0.12, S: 0.04, W: 0.12, ped: 0.04, platoon: true },
    overload:         { N: 0.62, E: 0.62, S: 0.62, W: 0.62, ped: 0.25 },
    light:            { N: 0.045, E: 0.045, S: 0.045, W: 0.045, ped: 0.025 }
  };
  var PLATOON_PERIOD = 40, PLATOON_LENGTH = 8, PLATOON_RATE = 0.85;

  function ratesAt(scenario, tick) {
    var base = SCENARIOS[scenario];
    var r = { N: base.N, E: base.E, S: base.S, W: base.W, ped: base.ped };
    if (base.platoon && tick % PLATOON_PERIOD < PLATOON_LENGTH) {
      r.N = PLATOON_RATE; r.S = PLATOON_RATE;
    }
    return r;
  }

  // One trace per (scenario, seed). Policies never see different demand.
  function generateTrace(scenario, seed) {
    var rng = mulberry32(hashSeed(scenario + ":" + seed));
    var arrivals = []; // per tick: [{approach,size,emergency}]
    var pedArrivals = []; // per tick: count
    var vehicles = 0, peds = 0, fingerprint = 2166136261;
    for (var t = 0; t < HORIZON; t++) {
      var rates = ratesAt(scenario, t);
      var list = [];
      for (var i = 0; i < APPROACHES.length; i++) {
        var ap = APPROACHES[i];
        var n = poisson(rng, rates[ap]);
        for (var j = 0; j < n; j++) {
          var v = {
            approach: ap,
            size: rng() < 0.15 ? 2 : 1,       // truck consumes 2 capacity
            emergency: rng() < 0.01
          };
          list.push(v); vehicles++;
          fingerprint = Math.imul(fingerprint ^ (t * 31 + i * 7 + v.size), 16777619);
        }
      }
      var pc = poisson(rng, rates.ped);
      peds += pc;
      fingerprint = Math.imul(fingerprint ^ (t * 17 + pc), 16777619);
      arrivals.push(list);
      pedArrivals.push(pc);
    }
    return {
      scenario: scenario, seed: seed, arrivals: arrivals,
      pedArrivals: pedArrivals, vehicles: vehicles, peds: peds,
      fingerprint: ("0000000" + (fingerprint >>> 0).toString(16)).slice(-8)
    };
  }

  /* ---------- simulation core ---------- */
  function Sim(policy, trace) {
    this.policy = policy;
    this.trace = trace;
    this.tick = 0;
    this.phase = "NS";
    this.phaseAge = 0;
    this.yellowLeft = 0;
    this.nextPhase = null;
    this.queues = { N: [], E: [], S: [], W: [] };
    this.upstream = { N: [], E: [], S: [], W: [] }; // blocked, still waiting
    this.pedQueue = [];
    this.credit = { N: 0, E: 0, S: 0, W: 0 }; // discharge capacity bank
    this.nextId = 1;
    this.arrived = 0; this.completed = 0;
    this.arrivedBy = { N: 0, E: 0, S: 0, W: 0 };
    this.completedBy = { N: 0, E: 0, S: 0, W: 0 };
    this.blockedTotal = 0;
    this.delays = [];
    this.pedDone = 0; this.pedWaits = [];
    this.wastedGreen = 0; this.switches = 0; this.preemptions = 0;
    this.emergencyDelays = [];
    this.justDischarged = []; // for rendering crossing vehicles/peds
    this.lastPhaseChangeTick = 0;
  }

  Sim.prototype.queueLen = function (phase) {
    if (phase === "PED") return this.pedQueue.length;
    var aps = PHASE_APPROACHES[phase];
    return this.queues[aps[0]].length + this.queues[aps[1]].length;
  };
  Sim.prototype.totalQueued = function () {
    var n = this.pedQueue.length;
    for (var i = 0; i < 4; i++) n += this.queues[APPROACHES[i]].length;
    return n;
  };
  Sim.prototype.upstreamNow = function () {
    var n = 0;
    for (var i = 0; i < 4; i++) n += this.upstream[APPROACHES[i]].length;
    return n;
  };
  Sim.prototype.oldestWait = function (phase) {
    var oldest = null, i, q;
    if (phase === "PED") {
      return this.pedQueue.length ? this.tick - this.pedQueue[0].arrival : 0;
    }
    var aps = PHASE_APPROACHES[phase];
    for (i = 0; i < aps.length; i++) {
      q = this.queues[aps[i]];
      if (q.length && (oldest === null || q[0].arrival < oldest)) oldest = q[0].arrival;
    }
    return oldest === null ? 0 : this.tick - oldest;
  };
  Sim.prototype.emergencyPhase = function () {
    for (var i = 0; i < 4; i++) {
      var q = this.queues[APPROACHES[i]];
      for (var j = 0; j < Math.min(3, q.length); j++) {
        if (q[j].emergency) return PHASE_OF[APPROACHES[i]];
      }
    }
    return null;
  };

  // The three decision rules. Returns the phase the policy wants next;
  // the caller enforces minimum green / yellow except where noted.
  Sim.prototype.desiredPhase = function () {
    var self = this;
    if (this.policy === "round_robin") {
      // Fixed splits regardless of queues: empty phases still get green.
      if (this.phaseAge >= RR_SPLITS[this.phase]) {
        return RR_ORDER[(RR_ORDER.indexOf(this.phase) + 1) % RR_ORDER.length];
      }
      return this.phase;
    }
    if (this.policy === "fifo") {
      // Oldest waiter overall (queue heads + ped head) picks the phase.
      var best = null, bestArrival = Infinity;
      APPROACHES.forEach(function (ap) {
        var q = self.queues[ap];
        if (q.length && q[0].arrival < bestArrival) {
          bestArrival = q[0].arrival; best = PHASE_OF[ap];
        }
      });
      if (this.pedQueue.length && this.pedQueue[0].arrival < bestArrival) best = "PED";
      return best || this.phase;
    }
    // adaptive — Traffic Protocol
    var emerg = this.emergencyPhase();
    if (emerg && emerg !== this.phase && this.phaseAge >= 2) return emerg;
    // Pedestrian guard: bounded wait, guaranteed service.
    if (this.phase !== "PED" && this.pedQueue.length &&
        this.oldestWait("PED") >= PED_GUARD_WAIT) return "PED";
    // Green-wave offset: a platoon is due shortly; be on NS when it lands.
    if (this.trace.scenario === "platoon" && this.phase !== "NS") {
      var untilPlatoon = (PLATOON_PERIOD - (this.tick % PLATOON_PERIOD)) % PLATOON_PERIOD;
      if (untilPlatoon <= 5 && this.queueLen("EW") <= 3 &&
          !(this.pedQueue.length && this.oldestWait("PED") >= PED_GUARD_WAIT)) {
        return "NS";
      }
    }
    var score = {};
    ["NS", "EW"].forEach(function (ph) {
      score[ph] = self.queueLen(ph) + Math.min(6, self.oldestWait(ph) / 10);
    });
    // Pedestrians: on demand, weight grows with wait so they are not starved
    // even before the hard guard fires. No peds waiting => never chosen.
    score.PED = this.pedQueue.length
      ? this.pedQueue.length * 0.8 + this.oldestWait("PED") / 8
      : -Infinity;
    var phases = ["NS", "EW", "PED"];
    var bestPhase = this.phase, bestScore = -Infinity;
    phases.forEach(function (ph) {
      if (ph !== self.phase && score[ph] > bestScore) {
        bestScore = score[ph]; bestPhase = ph;
      }
    });
    var currentEmpty = this.queueLen(this.phase) === 0;
    if (currentEmpty) {
      // Skip empty phases: move to the heaviest waiting demand, if any.
      return bestScore > 0 ? bestPhase : this.phase;
    }
    if (this.phase === "PED" && this.phaseAge >= 10 && bestScore > 0) return bestPhase;
    if (this.phaseAge >= MAX_GREEN_ADAPTIVE && bestScore > 0) return bestPhase;
    // Extend green while discharging unless another phase clearly outweighs.
    if (bestScore > score[this.phase] + 4) return bestPhase;
    return this.phase;
  };

  Sim.prototype.step = function () {
    var t = this.tick;
    this.justDischarged = [];
    // 1. Admit blocked upstream vehicles where storage freed up, then
    //    this tick's arrivals. Full approach => blocked upstream, counted.
    var i, ap;
    for (i = 0; i < 4; i++) {
      ap = APPROACHES[i];
      while (this.upstream[ap].length && this.queues[ap].length < STORAGE) {
        this.queues[ap].push(this.upstream[ap].shift());
      }
    }
    if (t < HORIZON) {
      var list = this.trace.arrivals[t];
      for (i = 0; i < list.length; i++) {
        var v = {
          id: this.nextId++, approach: list[i].approach, size: list[i].size,
          emergency: list[i].emergency, arrival: t
        };
        this.arrived++; this.arrivedBy[v.approach]++;
        if (this.queues[v.approach].length < STORAGE) this.queues[v.approach].push(v);
        else { this.upstream[v.approach].push(v); this.blockedTotal++; }
      }
      for (i = 0; i < this.trace.pedArrivals[t]; i++) {
        this.pedQueue.push({ id: this.nextId++, arrival: t });
      }
    }
    // 2. Yellow: lost time, nobody discharges.
    if (this.yellowLeft > 0) {
      this.yellowLeft--;
      if (this.yellowLeft === 0) {
        this.phase = this.nextPhase; this.nextPhase = null;
        this.phaseAge = 0; this.lastPhaseChangeTick = t;
      }
      this.tick++;
      return;
    }
    // 3. Policy decision (minimum green, except RR splits & preemption).
    var desired = this.desiredPhase();
    if (desired !== this.phase) {
      var preempt = this.policy === "adaptive" &&
        this.emergencyPhase() === desired;
      var maySwitch = this.policy === "round_robin" ||
        this.phaseAge >= MIN_GREEN || this.queueLen(this.phase) === 0 ||
        (preempt && this.phaseAge >= 2);
      if (maySwitch) {
        if (preempt) this.preemptions++;
        this.switches++;
        this.nextPhase = desired;
        this.yellowLeft = YELLOW_TICKS;
        this.tick++;
        return; // switch tick is lost time too
      }
    }
    // 4. Discharge the green phase. Capacity 1.5 size-units/tick/approach,
    //    halved when the junction is saturated (downstream blockage /
    //    gridlock): exits blocked => discharge slows for everyone.
    var discharged = 0;
    var saturated = this.totalQueued() > 40;
    if (this.phase === "PED") {
      var n = Math.min(PED_DISCHARGE, this.pedQueue.length);
      for (i = 0; i < n; i++) {
        var ped = this.pedQueue.shift();
        this.pedWaits.push(Math.max(0, t - ped.arrival));
        this.pedDone++; discharged++;
        this.justDischarged.push({ kind: "ped", id: ped.id });
      }
    } else {
      var aps = PHASE_APPROACHES[this.phase];
      for (i = 0; i < aps.length; i++) {
        ap = aps[i];
        this.credit[ap] = Math.min(3, this.credit[ap] + (saturated ? 0.75 : 1.5));
        while (this.queues[ap].length &&
               this.queues[ap][0].size <= this.credit[ap]) {
          var veh = this.queues[ap].shift();
          this.credit[ap] -= veh.size;
          var delay = Math.max(0, t - veh.arrival - FREE_FLOW);
          this.delays.push(delay);
          if (veh.emergency) this.emergencyDelays.push(delay);
          this.completed++; this.completedBy[ap]++; discharged++;
          this.justDischarged.push({
            kind: "vehicle", approach: ap, size: veh.size,
            emergency: veh.emergency, id: veh.id
          });
        }
        if (!this.queues[ap].length) this.credit[ap] = Math.min(this.credit[ap], 1.5);
      }
    }
    // Wasted green: discharged nobody while demand waited elsewhere.
    if (discharged === 0 && this.queueLen(this.phase) === 0) {
      var waitingElsewhere = ["NS", "EW", "PED"].some(function (ph) {
        return ph !== this.phase && this.queueLen(ph) > 0;
      }, this);
      if (waitingElsewhere) this.wastedGreen++;
    }
    this.phaseAge++;
    this.tick++;
  };

  function mean(xs) {
    if (!xs.length) return null;
    var s = 0; for (var i = 0; i < xs.length; i++) s += xs[i];
    return s / xs.length;
  }
  function percentile(xs, p) {
    if (!xs.length) return null;
    var sorted = xs.slice().sort(function (a, b) { return a - b; });
    return sorted[Math.min(sorted.length - 1, Math.floor(p * sorted.length))];
  }
  Sim.prototype.metrics = function () {
    var ratios = APPROACHES.map(function (ap) {
      return this.arrivedBy[ap] ? this.completedBy[ap] / this.arrivedBy[ap] : 1;
    }, this);
    var sum = ratios.reduce(function (a, b) { return a + b; }, 0);
    var sumSq = ratios.reduce(function (a, b) { return a + b * b; }, 0);
    return {
      policy: this.policy, tick: this.tick,
      arrived: this.arrived, completed: this.completed,
      queued: this.totalQueued() - this.pedQueue.length,
      upstream: this.upstreamNow(), blockedTotal: this.blockedTotal,
      meanDelay: mean(this.delays), p95Delay: percentile(this.delays, 0.95),
      maxDelay: this.delays.length ? Math.max.apply(null, this.delays) : null,
      pedDone: this.pedDone, pedMeanWait: mean(this.pedWaits),
      pedMaxWait: this.pedWaits.length ? Math.max.apply(null, this.pedWaits) : null,
      pedOldestNow: this.pedQueue.length ? this.tick - this.pedQueue[0].arrival : null,
      queues: {
        N: this.queues.N.length, E: this.queues.E.length,
        S: this.queues.S.length, W: this.queues.W.length,
        PED: this.pedQueue.length
      },
      wastedGreen: this.wastedGreen, switches: this.switches,
      preemptions: this.preemptions,
      throughput: this.tick ? this.completed / this.tick : null,
      jain: sumSq ? (sum * sum) / (4 * sumSq) : null,
      phase: this.phase, yellow: this.yellowLeft > 0, nextPhase: this.nextPhase
    };
  };

  function runPolicy(policy, trace, ticks) {
    var sim = new Sim(policy, trace);
    for (var i = 0; i < ticks; i++) sim.step();
    return sim.metrics();
  }

  /* ---------- rendering ---------- */
  var canvas = document.getElementById("junction");
  var ctx = canvas.getContext("2d");
  var W = 720, H = 560, CX = 360, CY = 280, ROAD = 76; // half road width
  var APPROACH_COLORS = { N: "#2f6f8f", E: "#8f5a2f", S: "#3d7a44", W: "#7a3d5e" };
  var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var visuals = []; // crossing vehicles/peds, purely visual

  function lanePos(approach, index) {
    // Inbound queue slots, head (index 0) at the stop line. Right-hand traffic.
    var gap = 30, stop = ROAD + 26;
    switch (approach) {
      case "N": return { x: CX - 38, y: CY - stop - index * gap, angle: Math.PI / 2 };
      case "S": return { x: CX + 38, y: CY + stop + index * gap, angle: -Math.PI / 2 };
      case "E": return { x: CX + stop + index * gap, y: CY - 38, angle: Math.PI };
      case "W": return { x: CX - stop - index * gap, y: CY + 38, angle: 0 };
    }
  }
  function exitPos(approach) {
    switch (approach) {
      case "N": return { x: CX - 38, y: CY + ROAD + 70 };
      case "S": return { x: CX + 38, y: CY - ROAD - 70 };
      case "E": return { x: CX - ROAD - 70, y: CY - 38 };
      case "W": return { x: CX + ROAD + 70, y: CY + 38 };
    }
  }

  function drawVehicle(x, y, angle, approach, size, emergency) {
    var len = size === 2 ? 34 : 24, wid = 16;
    ctx.save(); ctx.translate(x, y); ctx.rotate(angle);
    ctx.fillStyle = emergency ? "#f2ede0" : APPROACH_COLORS[approach];
    ctx.strokeStyle = emergency ? "#b3261e" : "rgba(0,0,0,.45)";
    ctx.lineWidth = emergency ? 2.5 : 1;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(-len / 2, -wid / 2, len, wid, 4);
    else ctx.rect(-len / 2, -wid / 2, len, wid);
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = emergency ? "#b3261e" : "#ffffff";
    ctx.font = "bold 10px system-ui, sans-serif";
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(emergency ? "!" : approach, 0, 0);
    ctx.restore();
  }

  function signalState(sim, approach) {
    // Returns "R" | "Y" | "G" for an approach head; PED heads handled apart.
    if (sim.yellowLeft > 0) {
      return PHASE_OF[approach] === sim.phase ? "Y" : "R";
    }
    return PHASE_OF[approach] === sim.phase ? "G" : "R";
  }
  function drawSignalHead(x, y, state, label) {
    ctx.save();
    ctx.fillStyle = "#20241f";
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x - 13, y - 34, 26, 68, 6);
    else ctx.rect(x - 13, y - 34, 26, 68);
    ctx.fill();
    var lamps = [["R", "#e5484d", -22], ["Y", "#f5b921", 0], ["G", "#46a758", 22]];
    ctx.font = "bold 9px system-ui, sans-serif";
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    lamps.forEach(function (lamp) {
      var on = state === lamp[0];
      ctx.beginPath(); ctx.arc(x, y + lamp[2], 8, 0, Math.PI * 2);
      ctx.fillStyle = on ? lamp[1] : "#3a3f3a"; ctx.fill();
      ctx.fillStyle = on ? "#111" : "#9aa39a";
      ctx.fillText(lamp[0], x, y + lamp[2]);
    });
    ctx.fillStyle = "#20241f";
    ctx.font = "bold 12px system-ui, sans-serif";
    ctx.fillText(label, x, y - 44);
    ctx.restore();
  }

  function draw(sim, tickFloat) {
    ctx.clearRect(0, 0, W, H);
    // Corner blocks
    ctx.fillStyle = "#ddd8c4"; ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = "#cfc9ae";
    [[24, 24, 210, 140], [486, 24, 210, 140], [24, 396, 210, 140], [486, 396, 210, 140]]
      .forEach(function (b) { ctx.fillRect(b[0], b[1], b[2], b[3]); });
    ctx.fillStyle = "#6b705f"; ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
    ctx.fillText("buildings", 36, 48); ctx.fillText("buildings", 498, 48);
    ctx.fillText("buildings", 36, 420); ctx.fillText("buildings", 498, 420);
    // Roads
    ctx.fillStyle = "#33383b";
    ctx.fillRect(CX - ROAD, 0, ROAD * 2, H);
    ctx.fillRect(0, CY - ROAD, W, ROAD * 2);
    // Centre dashes
    ctx.strokeStyle = "#e8e2cc"; ctx.lineWidth = 2; ctx.setLineDash([12, 12]);
    ctx.beginPath(); ctx.moveTo(CX, 0); ctx.lineTo(CX, CY - ROAD);
    ctx.moveTo(CX, CY + ROAD); ctx.lineTo(CX, H);
    ctx.moveTo(0, CY); ctx.lineTo(CX - ROAD, CY);
    ctx.moveTo(CX + ROAD, CY); ctx.lineTo(W, CY); ctx.stroke();
    ctx.setLineDash([]);
    // Zebra crossings on all four arms
    ctx.fillStyle = "rgba(255,255,255,.85)";
    var i, s;
    for (i = 0; i < 6; i++) {
      s = -ROAD + 8 + i * 26;
      ctx.fillRect(CX + s, CY - ROAD - 20, 15, 14); // north arm
      ctx.fillRect(CX + s, CY + ROAD + 6, 15, 14);  // south arm
      ctx.fillRect(CX - ROAD - 20, CY + s, 14, 15); // west arm
      ctx.fillRect(CX + ROAD + 6, CY + s, 14, 15);  // east arm
    }
    // Approach labels (paper backing: readable over asphalt, not colour alone)
    ctx.font = "bold 16px system-ui, sans-serif";
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    function approachLabel(text, x, y) {
      var w = ctx.measureText(text).width + 16;
      ctx.fillStyle = "#f4f1e8";
      ctx.fillRect(x - w / 2, y - 13, w, 26);
      ctx.fillStyle = "#20241f";
      ctx.fillText(text, x, y);
    }
    approachLabel("N — North, queue " + sim.queues.N.length, CX, 18);
    approachLabel("S — South, queue " + sim.queues.S.length, CX, H - 18);
    ctx.save(); ctx.translate(18, CY); ctx.rotate(-Math.PI / 2);
    approachLabel("W — West, queue " + sim.queues.W.length, 0, 0); ctx.restore();
    ctx.save(); ctx.translate(W - 18, CY); ctx.rotate(Math.PI / 2);
    approachLabel("E — East, queue " + sim.queues.E.length, 0, 0); ctx.restore();
    ctx.textBaseline = "alphabetic";

    // Queued vehicles (cap drawn slots; overflow stated in words)
    APPROACHES.forEach(function (ap) {
      var q = sim.queues[ap];
      var drawn = Math.min(q.length, 6);
      for (var j = drawn - 1; j >= 0; j--) {
        var p = lanePos(ap, j);
        drawVehicle(p.x, p.y, p.angle, ap, q[j].size, q[j].emergency);
      }
      if (q.length > drawn) {
        var tail = lanePos(ap, drawn);
        ctx.fillStyle = "#fff"; ctx.font = "bold 12px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("+" + (q.length - drawn) + " more queued",
          Math.max(76, Math.min(W - 76, tail.x)),
          Math.max(16, Math.min(H - 16, tail.y)));
      }
      var up = sim.upstream[ap].length;
      if (up > 0) {
        var edge = lanePos(ap, 7);
        ctx.fillStyle = "#b3261e"; ctx.font = "bold 12px system-ui, sans-serif";
        ctx.fillText(up + " blocked upstream",
          Math.max(76, Math.min(W - 76, edge.x)),
          Math.max(30, Math.min(H - 30, edge.y)));
      }
    });

    // Crossing visuals (interpolated; snapped under reduced motion)
    visuals = visuals.filter(function (vis) {
      var progress = reducedMotion ? 1 : (tickFloat - vis.startTick) / 2.5;
      if (progress >= 1) return false;
      if (vis.kind === "vehicle") {
        var from = lanePos(vis.approach, 0), to = exitPos(vis.approach);
        drawVehicle(from.x + (to.x - from.x) * progress,
                    from.y + (to.y - from.y) * progress,
                    from.angle, vis.approach, vis.size, vis.emergency);
      } else {
        // Pedestrian crossing the north arm, west to east.
        var px = CX - ROAD + (ROAD * 2) * progress + (vis.id % 5) * 4;
        ctx.beginPath(); ctx.arc(px, CY - ROAD - 13, 5, 0, Math.PI * 2);
        ctx.fillStyle = "#20241f"; ctx.fill();
        ctx.fillStyle = "#fff"; ctx.font = "bold 7px system-ui, sans-serif";
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText("P", px, CY - ROAD - 13);
      }
      return true;
    });

    // Waiting pedestrians at the north-east corner, counted in words.
    var pedN = sim.pedQueue.length;
    for (i = 0; i < Math.min(pedN, 10); i++) {
      var wx = CX + ROAD + 86 + (i % 5) * 14, wy = CY - ROAD - 34 + Math.floor(i / 5) * 14;
      ctx.beginPath(); ctx.arc(wx, wy, 5, 0, Math.PI * 2);
      ctx.fillStyle = "#20241f"; ctx.fill();
    }
    ctx.fillStyle = "#20241f"; ctx.font = "bold 13px system-ui, sans-serif";
    ctx.textAlign = "left";
    ctx.fillText("PED waiting: " + pedN, CX + ROAD + 80, CY - ROAD - 48);

    // Signal heads: one per approach + a pedestrian head.
    drawSignalHead(CX - ROAD - 26, CY - ROAD - 44, signalState(sim, "N"), "N");
    drawSignalHead(CX + ROAD + 26, CY + ROAD + 44, signalState(sim, "S"), "S");
    drawSignalHead(CX + ROAD + 44, CY - ROAD - 26, signalState(sim, "E"), "E");
    drawSignalHead(CX - ROAD - 44, CY + ROAD + 26, signalState(sim, "W"), "W");
    var pedState = sim.yellowLeft > 0 && sim.phase === "PED" ? "Y"
      : sim.phase === "PED" && sim.yellowLeft === 0 ? "G" : "R";
    drawSignalHead(CX - ROAD - 72, CY - ROAD - 44, pedState, "PED");
  }

  /* ---------- UI wiring ---------- */
  function $(id) { return document.getElementById(id); }
  var POLICY_NAMES = {
    fifo: "FIFO — oldest first",
    round_robin: "Round-robin — fixed splits",
    adaptive: "Adaptive — Traffic Protocol"
  };
  var trace = null, sim = null;
  var running = !reducedMotion; // reduced motion: start paused, step manually
  var speed = 1, accumulator = 0, lastFrame = null, tickFloat = 0;
  var lastAnnouncedPhase = "";

  function fmt(x, digits) {
    return x === null || x === undefined ? "—" : x.toFixed(digits);
  }
  function selectedPolicy() {
    var el = document.querySelector('input[name="policy"]:checked');
    return el ? el.value : "adaptive";
  }

  function renderCompare() {
    var body = $("compareBody");
    body.innerHTML = "";
    ["fifo", "round_robin", "adaptive"].forEach(function (policy) {
      var m = runPolicy(policy, trace, COMPARE_TICKS);
      var tr = document.createElement("tr");
      if (policy === selectedPolicy()) tr.className = "selected";
      var cells = [
        POLICY_NAMES[policy] + (policy === selectedPolicy() ? " (selected)" : ""),
        m.completed, fmt(m.meanDelay, 1), fmt(m.p95Delay, 0),
        fmt(m.pedMeanWait, 1), fmt(m.pedMaxWait, 0),
        m.wastedGreen, m.switches, m.blockedTotal
      ];
      cells.forEach(function (c) {
        var td = document.createElement("td");
        td.textContent = c;
        tr.appendChild(td);
      });
      body.appendChild(tr);
    });
  }

  function updateCounters() {
    var m = sim.metrics();
    var phaseText = m.yellow
      ? "Phase: YELLOW — " + m.phase + " ending, switching to " + m.nextPhase +
        " (lost time, nobody discharges)"
      : "Phase: " + PHASE_WORDS[m.phase];
    $("phaseLabel").textContent = phaseText;
    if (phaseText !== lastAnnouncedPhase) {
      lastAnnouncedPhase = phaseText;
      $("liveSummary").textContent = phaseText + ". Completed " + m.completed +
        " vehicles. Queues N " + m.queues.N + ", E " + m.queues.E +
        ", S " + m.queues.S + ", W " + m.queues.W + ", pedestrians " + m.queues.PED + ".";
    }
    $("cTick").textContent = m.tick;
    $("cCompleted").textContent = m.completed;
    $("cArrived").textContent = m.arrived;
    $("cMeanDelay").textContent = fmt(m.meanDelay, 1);
    $("cP95Delay").textContent = fmt(m.p95Delay, 0);
    $("cPedDone").textContent = m.pedDone;
    $("cPedMean").textContent = fmt(m.pedMeanWait, 1);
    $("cPedMax").textContent = fmt(m.pedMaxWait, 0);
    $("cPedOldest").textContent =
      m.pedOldestNow === null ? "none waiting" : m.pedOldestNow + " ticks";
    $("cQueues").textContent =
      m.queues.N + " / " + m.queues.E + " / " + m.queues.S + " / " +
      m.queues.W + " / " + m.queues.PED;
    $("cBlockedNow").textContent = m.upstream;
    $("cBlockedTotal").textContent = m.blockedTotal;
    $("cWasted").textContent = m.wastedGreen;
    $("cSwitches").textContent = m.switches;
    $("cPreempt").textContent = m.preemptions;
    $("cThroughput").textContent = fmt(m.throughput, 2);
    $("cJain").textContent = fmt(m.jain, 2);
  }

  function reset(newTrace) {
    if (newTrace || !trace) {
      var seed = parseInt($("seed").value, 10);
      if (!isFinite(seed) || seed < 1) seed = 42;
      trace = generateTrace($("scenario").value, seed);
      $("traceInfo").textContent =
        "Demand trace #" + trace.fingerprint + " — scenario " + trace.scenario +
        ", seed " + trace.seed + ": " + trace.vehicles + " vehicles + " +
        trace.peds + " pedestrians planned over " + HORIZON +
        " ticks. Identical for every policy; switching policy replays it from tick 0.";
    }
    sim = new Sim(selectedPolicy(), trace);
    visuals = []; accumulator = 0; tickFloat = 0; lastAnnouncedPhase = "";
    updateCounters();
    draw(sim, 0);
    renderCompare();
  }

  function advanceOneTick() {
    sim.step();
    sim.justDischarged.forEach(function (d) {
      visuals.push({
        kind: d.kind, approach: d.approach, size: d.size,
        emergency: d.emergency, id: d.id, startTick: sim.tick - 1
      });
    });
    updateCounters();
  }

  function frame(now) {
    if (lastFrame === null) lastFrame = now;
    var dt = Math.min(250, now - lastFrame);
    lastFrame = now;
    if (running) {
      accumulator += dt * speed;
      var tickMs = 450;
      while (accumulator >= tickMs) {
        accumulator -= tickMs;
        advanceOneTick();
      }
      tickFloat = sim.tick + accumulator / tickMs;
    } else {
      tickFloat = sim.tick;
    }
    draw(sim, tickFloat);
    requestAnimationFrame(frame);
  }

  function setRunning(next) {
    running = next;
    $("pauseBtn").textContent = running ? "Pause" : "Resume";
    $("pauseBtn").setAttribute("aria-pressed", running ? "false" : "true");
  }

  document.querySelectorAll('input[name="policy"]').forEach(function (el) {
    el.addEventListener("change", function () { reset(false); });
  });
  $("scenario").addEventListener("change", function () { reset(true); });
  $("seed").addEventListener("change", function () { reset(true); });
  $("pauseBtn").addEventListener("click", function () { setRunning(!running); });
  $("stepBtn").addEventListener("click", function () {
    setRunning(false); advanceOneTick(); draw(sim, sim.tick);
  });
  $("resetBtn").addEventListener("click", function () { reset(false); });
  $("speed").addEventListener("change", function () {
    speed = parseFloat($("speed").value) || 1;
  });
  document.addEventListener("keydown", function (e) {
    var tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
    if (e.key === "p" || e.key === "P") setRunning(!running);
    else if (e.key === ".") { setRunning(false); advanceOneTick(); draw(sim, sim.tick); }
    else if (e.key === "r" || e.key === "R") reset(false);
  });

  // Exposed for headless verification; the page itself needs none of this.
  window.TrafficDemo = {
    generateTrace: generateTrace, runPolicy: runPolicy, Sim: Sim,
    getSim: function () { return sim; },
    getTrace: function () { return trace; }
  };

  reset(true);
  setRunning(running);
  if (reducedMotion) {
    $("traceInfo").textContent +=
      " Reduced motion is on: the simulation starts paused — use Step or Resume.";
  }
  $("loading").remove();
  requestAnimationFrame(frame);
})();

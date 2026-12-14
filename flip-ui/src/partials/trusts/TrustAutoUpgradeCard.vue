<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

<!-- The Trust Admin's auto-upgrade control, a section of My Trust's settings panel (FLIP#2182): the on/off switch,
     the optional maintenance window, the release the trust runs against the one the hub runs, why a pending upgrade
     has not started, and the last attempt. The page owns the fetch and the save; this section only edits a draft of
     the settings and emits it. A Trust no upgrade agent has ever checked in for (Docker Compose, or a chart
     without the agent) cannot upgrade itself, so it is not offered the switch or the window (FLIP#2515). -->
<template>
    <section data-test="auto-upgrade-card" aria-labelledby="auto-upgrade-heading">
        <div class="flex items-start justify-between gap-4">
            <div class="min-w-0">
                <h3 id="auto-upgrade-heading" class="text-base font-semibold text-gray-900 dark:text-gray-100">
                    Automatic upgrades
                </h3>
                <p data-test="auto-upgrade-summary" class="mt-1 text-note text-gray-600 dark:text-gray-300">
                    {{ summary }}
                </p>
            </div>
            <Switch
                :model-value="draft.enabled"
                :disabled="saving || unavailable"
                data-test="auto-upgrade-switch"
                aria-label="Automatic upgrades"
                class="relative inline-flex items-center h-6 transition-colors rounded-full shrink-0 w-11 focus:outline-none focus:ring-2 focus:ring-primary-500 focus:ring-offset-2 dark:ring-offset-dark-canvas"
                :class="[
                    draft.enabled ? 'bg-primary-600 dark:bg-primary-400' : 'bg-gray-300 dark:bg-dark-raised',
                    (saving || unavailable) && 'opacity-60 cursor-not-allowed'
                ]"
                @update:model-value="toggle"
            >
                <span
                    data-test="auto-upgrade-knob"
                    class="inline-block w-4 h-4 transition-transform transform bg-white rounded-full dark:bg-gray-200"
                    :class="draft.enabled ? 'translate-x-6' : 'translate-x-1'"
                />
            </Switch>
        </div>

        <dl class="grid grid-cols-2 mt-4 border border-gray-200 rounded-lg bg-gray-50 dark:bg-dark-canvas dark:border-dark-border">
            <div class="px-3 py-2.5">
                <dt class="text-note text-gray-500 dark:text-gray-300">
                    This Trust runs
                </dt>
                <dd data-test="auto-upgrade-current" class="mt-1 font-mono text-sm font-semibold text-gray-900 dark:text-gray-100">
                    {{ autoUpgrade.currentRelease ?? "—" }}
                </dd>
            </div>
            <div class="px-3 py-2.5 border-l border-gray-200 dark:border-dark-border">
                <dt class="text-note text-gray-500 dark:text-gray-300">
                    The hub runs
                </dt>
                <dd data-test="auto-upgrade-target" class="mt-1 font-mono text-sm font-semibold text-gray-900 dark:text-gray-100">
                    {{ autoUpgrade.targetRelease ?? "—" }}
                </dd>
            </div>
        </dl>

        <!-- Status line: what the agent is doing about the gap, if any. -->
        <div
            data-test="auto-upgrade-status"
            :data-state="statusView.key"
            class="flex items-start gap-2 px-3 py-2.5 mt-3 text-[12.5px] font-semibold border rounded-lg"
            :class="statusView.classes"
        >
            <span aria-hidden="true">{{ statusView.icon }}</span>
            <span>{{ statusView.text }}</span>
        </div>
        <ul v-if="blockerTexts.length" data-test="auto-upgrade-blockers" class="mt-2 ml-1 space-y-1 text-[12.5px] text-gray-600 dark:text-gray-300">
            <li v-for="text in blockerTexts" :key="text" class="flex gap-2">
                <span aria-hidden="true">·</span>
                <span>{{ text }}</span>
            </li>
        </ul>
        <!-- A FAILED attempt is never retried on its own; the operator who has checked the Trust is the
             only one who can release it, so the control has to live here rather than in a runbook. -->
        <button
            v-if="statusView.key === 'failed'"
            type="button"
            data-test="auto-upgrade-clear-failure"
            class="px-3.5 py-2 mt-3 text-sm font-semibold border rounded-md text-gray-800 border-gray-300 hover:bg-gray-50 disabled:opacity-50 disabled:cursor-not-allowed dark:text-gray-100 dark:border-dark-border dark:hover:bg-dark-surface"
            :disabled="clearing"
            @click="emit('clear-failure')"
        >
            {{ clearing ? "Clearing…" : "Try this release again" }}
        </button>

        <div v-if="autoUpgrade.lastAttempt" data-test="auto-upgrade-last-attempt" class="mt-4 text-[12.5px] text-gray-600 dark:text-gray-300">
            Last attempt:
            <span class="font-semibold" :class="autoUpgrade.lastAttempt.state === 'FAILED' ? 'text-red-700 dark:text-red-300' : ''">
                {{ autoUpgrade.lastAttempt.state === "FAILED" ? "failed" : "succeeded" }}
            </span>
            at <span class="font-mono">{{ autoUpgrade.lastAttempt.release }}</span>,
            {{ shortDate(autoUpgrade.lastAttempt.at) }}
            <pre
                v-if="autoUpgrade.lastAttempt.state === 'FAILED' && autoUpgrade.lastAttempt.detail"
                data-test="auto-upgrade-failure-detail"
                class="p-3 mt-2 overflow-x-auto font-mono text-[11px] text-gray-800 bg-gray-50 border border-gray-200 rounded-lg dark:bg-dark-surface dark:border-dark-border dark:text-gray-200"
            >{{ autoUpgrade.lastAttempt.detail }}</pre>
        </div>

        <!-- Who last changed it (FLIP#2177): a change by hub support is visible to the trust. -->
        <p v-if="autoUpgrade.lastChange" data-test="auto-upgrade-last-change" class="mt-2 text-[12.5px] text-gray-600 dark:text-gray-300">
            Last changed by
            <span class="font-semibold text-gray-900 dark:text-gray-100">{{ autoUpgrade.lastChange.by }}</span>
            <template v-if="autoUpgrade.lastChange.actedAs === 'HUB'">
                (FLIP support)
            </template>,
            {{ shortDate(autoUpgrade.lastChange.at) }}
        </p>

        <!-- Maintenance window -->
        <fieldset v-if="!unavailable" class="pt-4 mt-5 border-t border-gray-200 dark:border-dark-border" :disabled="saving">
            <legend class="sr-only">
                Maintenance window
            </legend>
            <p class="text-[13px] font-semibold text-gray-900 dark:text-gray-100">
                Maintenance window
            </p>
            <p class="mt-1 text-[12.5px] text-gray-600 dark:text-gray-300">
                Upgrades start only inside this window, in this Trust's own time. Leave both times empty to allow any
                time of day.
            </p>
            <div class="grid grid-cols-2 gap-3 mt-3">
                <label class="text-[12px] text-gray-600 dark:text-gray-300">
                    From
                    <input
                        v-model="draft.windowStart"
                        data-test="auto-upgrade-window-start"
                        type="time"
                        class="block w-full mt-1 text-sm border-gray-300 rounded-md dark:bg-dark-surface dark:border-dark-border"
                    >
                </label>
                <label class="text-[12px] text-gray-600 dark:text-gray-300">
                    Until
                    <input
                        v-model="draft.windowEnd"
                        data-test="auto-upgrade-window-end"
                        type="time"
                        class="block w-full mt-1 text-sm border-gray-300 rounded-md dark:bg-dark-surface dark:border-dark-border"
                    >
                </label>
            </div>
            <label class="block mt-3 text-[12px] text-gray-600 dark:text-gray-300">
                Time zone
                <input
                    v-model="draft.timezone"
                    data-test="auto-upgrade-timezone"
                    type="text"
                    placeholder="Europe/London"
                    class="block w-full mt-1 text-sm border-gray-300 rounded-md dark:bg-dark-surface dark:border-dark-border"
                >
            </label>
            <p v-if="windowError" data-test="auto-upgrade-window-error" class="mt-2 text-[12.5px] text-red-700 dark:text-red-300">
                {{ windowError }}
            </p>
            <button
                type="button"
                data-test="auto-upgrade-save"
                class="px-3.5 py-2 mt-3 text-sm font-semibold text-white rounded-md bg-primary-600 hover:bg-primary-700 disabled:opacity-50 disabled:cursor-not-allowed"
                :disabled="!dirty || !!windowError || saving"
                @click="emit('save', normalize(draft))"
            >
                Save window
            </button>
        </fieldset>
    </section>
</template>

<script setup lang="ts">
import { Switch } from "@headlessui/vue";
import { computed, reactive, watch } from "vue";

import type { AutoUpgradeBlocker,
    AutoUpgradeState,
    IAutoUpgrade,
    IAutoUpgradeSettings } from "@/services/trust-service";
import { shortDate } from "@/utils/trust-decisions";

const props = defineProps<{
    autoUpgrade: IAutoUpgrade;
    saving?: boolean;
    clearing?: boolean;
}>();

const emit = defineEmits<{
    (e: "save", settings: IAutoUpgradeSettings): void;
    (e: "clear-failure"): void;
}>();

const fromServer = (a: IAutoUpgrade): IAutoUpgradeSettings => ({
    enabled: a.enabled,
    windowStart: a.windowStart,
    windowEnd: a.windowEnd,
    timezone: a.timezone
});

const draft = reactive<IAutoUpgradeSettings>(fromServer(props.autoUpgrade));

// No agent has ever asked the hub for this Trust's policy, so nothing in the Trust would act on the switch.
const noAgent = computed(() => !props.autoUpgrade.agentSeen);
// A switch that is already on stays usable, so it can be switched off.
const unavailable = computed(() => noAgent.value && !draft.enabled);
const summary = computed(() => {
    if (draft.enabled) return "On. This Trust moves to the hub's release by itself when no training is running on it.";
    if (noAgent.value) return "Not available. This Trust has no upgrade agent, so an operator upgrades it by hand.";

    return "Off. An operator upgrades this Trust by hand.";
});

// A fresh answer from the hub replaces the draft — but swrv hands back a new object on every
// revalidation (every 30s, and on window focus), so resetting unconditionally wipes a half-typed
// window mid-edit. Reset only when the server's values actually moved, or when there is nothing
// unsaved to lose.
const sameSettings = (a: IAutoUpgradeSettings, b: IAutoUpgradeSettings) => a.enabled === b.enabled
    && a.windowStart === b.windowStart
    && a.windowEnd === b.windowEnd
    && a.timezone === b.timezone;
watch(() => props.autoUpgrade, (next, previous) => {
    if (!dirty.value || !sameSettings(fromServer(next), fromServer(previous))) {
        Object.assign(draft, fromServer(next));
    }
});

// The switch saves at once; the window needs its own Save, because two half-typed times are not a window.
const toggle = (enabled: boolean) => {
    draft.enabled = enabled;
    emit("save", {
        ...fromServer(props.autoUpgrade),
        enabled
    });
};

const blank = (v: string | null) => (v ?? "") === "";
// The draft holds "" for a cleared input (that is what <input type="time"> gives back), but the hub
// stores "no window" as NULL and rejects an empty string as a time. Normalise on the way out so
// clearing both inputs actually clears the window instead of returning 422.
const normalize = (s: IAutoUpgradeSettings): IAutoUpgradeSettings => ({
    enabled: s.enabled,
    windowStart: s.windowStart || null,
    windowEnd: s.windowEnd || null,
    timezone: s.timezone || null
});
const dirty = computed(() => {
    const saved = fromServer(props.autoUpgrade);

    return (draft.windowStart || null) !== saved.windowStart
        || (draft.windowEnd || null) !== saved.windowEnd
        || (draft.timezone || null) !== saved.timezone;
});
const windowError = computed(() => {
    if (blank(draft.windowStart) !== blank(draft.windowEnd)) return "Set both the start and the end of the window, or clear both.";
    if (!blank(draft.windowStart) && blank(draft.timezone)) return "Name the Trust's time zone, e.g. Europe/London.";
    if (!blank(draft.windowStart) && draft.windowStart === draft.windowEnd) return "The window cannot start and end at the same time.";

    return "";
});

const BLOCKER_TEXT: Record<AutoUpgradeBlocker, string> = {
    JOBS_RUNNING: "A training job that uses this Trust is running. The upgrade waits for it to finish.",
    OUTSIDE_WINDOW: "It is outside the maintenance window. The upgrade starts when the window opens.",
    SITE_UNHEALTHY: "This Trust is not healthy, so the upgrade is holding off until it is. See the status above.",
    AGENT_OFFLINE: "The upgrade agent in the Trust's cluster has not checked in recently."
};
const NO_AGENT_TEXT = "No upgrade agent has ever checked in for this Trust, so nothing will upgrade it. Switch this off unless the agent is being installed.";
// The agent's detail is appended to the one blocker it belongs to, so an admin reading
// "not healthy" also sees which check failed rather than having to ask the site operator.
const DETAILED: AutoUpgradeBlocker[] = ["SITE_UNHEALTHY"];
const blockerTexts = computed(() => {
    const a = props.autoUpgrade;

    return (a.state === "PENDING" ? a.blockers : []).map(b => {
        const text = b === "AGENT_OFFLINE" && noAgent.value ? NO_AGENT_TEXT : BLOCKER_TEXT[b] ?? b;

        return a.blockerDetail && DETAILED.includes(b) ? `${text} (${a.blockerDetail})` : text;
    });
});

interface IStatusView { key: string; icon: string; text: string; classes: string }
const NEUTRAL = "bg-gray-50 border-gray-200 text-gray-700 dark:bg-dark-surface dark:border-dark-border dark:text-gray-200";
const AMBER = "bg-amber-500/10 border-amber-500/30 text-amber-800 dark:text-amber-300";
const RED = "bg-red-500/[0.08] border-red-500/25 text-red-800 dark:text-red-300";
const GREEN = "bg-green-500/10 border-green-500/30 text-green-800 dark:text-green-300";

const statusView = computed<IStatusView>(() => {
    const a = props.autoUpgrade;
    const state: AutoUpgradeState = a.state;
    if (state === "FAILED") return {
        key: "failed",
        icon: "✕",
        classes: RED,
        text: "The last upgrade failed. Nothing is retried until an operator has checked the Trust."
    };
    if (state === "IN_PROGRESS") return {
        key: "in-progress",
        icon: "↻",
        classes: AMBER,
        text: `Upgrading to ${a.targetRelease ?? "the hub's release"}. New training jobs wait until it finishes.`
    };
    if (state === "NO_TARGET") return {
        key: "no-target",
        icon: "–",
        classes: NEUTRAL,
        text: "The hub runs a development build, not a release, so there is nothing to upgrade to."
    };
    if (state === "UNKNOWN") return {
        key: "unknown",
        icon: "?",
        classes: NEUTRAL,
        text: "This Trust reports no release (a development build), so the hub cannot tell whether it is behind."
    };
    if (state === "PENDING" && a.enabled) return {
        key: "pending",
        icon: "⏳",
        classes: AMBER,
        text: `Upgrade to ${a.targetRelease ?? "the hub's release"} is waiting${a.pendingSince ? ` since ${shortDate(a.pendingSince)}` : ""}.`
    };
    if (state === "PENDING") return {
        key: "behind",
        icon: "⚠",
        classes: AMBER,
        text: `This Trust is behind the hub (${a.targetRelease ?? "newer release"}). ${noAgent.value ? "An operator upgrades it by hand." : "Turn automatic upgrades on, or upgrade it by hand."}`
    };

    return {
        key: "up-to-date",
        icon: "✓",
        classes: state === "SUCCEEDED" ? GREEN : NEUTRAL,
        text: "This Trust runs the hub's release."
    };
});
</script>

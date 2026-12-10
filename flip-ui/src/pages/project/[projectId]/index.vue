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

<!-- eslint-disable vue/multi-word-component-names -->
<route lang="yaml">
    name: Project
</route>

<template>
    <div v-if="project" class="relative flex flex-col h-full overflow-hidden">
        <!-- Page column. Below lg it is the page scroller (stacked, content-height
             cards, exactly as before); at lg+ it is a fixed-height flex column so the
             three cards can fill the viewport and own their own scrollbars. -->
        <div class="flex flex-col flex-1 min-h-0 overflow-y-auto lg:overflow-hidden">
            <header class="px-6 pt-4 shrink-0">
                <router-link
                    to="/projects"
                    class="text-xs font-semibold text-gray-500 hover:text-primary-500 dark:text-gray-300 dark:hover:text-primary-300"
                >
                    Projects
                </router-link>
                <div class="flex items-center justify-between gap-4 mt-2">
                    <h1 class="text-3xl font-semibold font-heading mt-1 text-gray-900 dark:text-gray-100 truncate">
                        <span class="max-w-2xl truncate">{{ project.name }}</span>
                    </h1>
                    <!-- Below lg the chip/button labels hide (icon + tooltip only) so the
                         actions stop squashing the truncating project name. -->
                    <div class="flex items-center gap-3 shrink-0">
                        <div
                            v-if="isProjectStaged()"
                            data-test="awaiting-approval-badge"
                            class="flex items-center shrink-0 gap-3 text-sm"
                            title="Awaiting Approval"
                        >
                            <AiCircledIcon>
                                <icon-ph-clock class="w-4 h-4" />
                            </AiCircledIcon>
                            <span class="hidden lg:inline">Awaiting Approval</span>
                        </div>
                        <div
                            data-test="user-count-pill"
                            class="flex items-center shrink-0 gap-1.5 rounded-full px-2.5 py-1 text-sm font-semibold
                                   text-primary-500 dark:text-primary-200 bg-primary-100 dark:bg-dark-raised
                                   dark:ring dark:ring-primary-400 dark:ring-offset-2 dark:ring-offset-dark-canvas"
                            :title="getUserCountMessage()"
                        >
                            <icon-ph-user class="w-4 h-4 shrink-0" />
                            <span>{{ totalUserCount }} <span class="hidden lg:inline">{{ totalUserCount === 1 ? "User" : "Users" }}</span></span>
                        </div>
                        <AiGuard :permissions="unstageProjectPermissions">
                            <template v-if="isProjectStaged()">
                                <AiButton
                                    primary
                                    data-test="unstage-project-btn"
                                    aria-label="Unstage Project"
                                    tooltip="Unstage Project"
                                    @click="unstageProjectOpen = true"
                                >
                                    <icon-ph-clipboard class="lg:mr-2" />
                                    <span class="hidden lg:inline">Unstage Project</span>
                                </AiButton>
                                <AiConfirmModal
                                    :dialog="unstageProjectOpen"
                                    small
                                    title="Unstage Project"
                                    description="Are you sure you want to unstage the project?"
                                    continue-button-text="Unstage Project"
                                    :submitting="unstagingProject"
                                    :continue-action="unstageCurrentProject"
                                    @close-modal="unstageProjectOpen = false"
                                />
                            </template>
                        </AiGuard>
                        <!-- A Trust Admin reading a project staged at their trust (FLIP#1258) cannot edit it. -->
                        <AiGuard
                            v-if="!readsOnlyAsTrustAdmin(project)"
                            :permissions="editProjectPermissions"
                            :bypass="isOwnerOrHasAccess() || isViewer"
                        >
                            <AiButton
                                light
                                data-test="edit-project-btn"
                                :aria-label="isViewer ? 'View Project' : 'Edit Project'"
                                :tooltip="isViewer ? 'View Project' : 'Edit Project'"
                                @click.capture="editDrawerOpen = true"
                            >
                                <icon-ph-pencil-simple v-if="!isViewer" class="lg:mr-2" />
                                <icon-mdi-eye-outline v-else class="lg:mr-2" />
                                <span class="hidden lg:inline">{{ isViewer ? "View Project" : "Edit Project" }}</span>
                            </AiButton>
                        </AiGuard>
                    </div>
                </div>
            </header>

            <!-- The lifecycle sits outside the card grid so the grid can be the single
                 flex-1 row. The 32px above the track is this pt-4 plus the track's my-4;
                 the 32px below is the track's my-4 plus the grid's own p-4, so no bottom
                 padding here. -->
            <div class="px-4 pt-4 shrink-0">
                <LifecycleTrack :steps="steps" class="my-4" />
            </div>

            <div
                data-test="project-workspace"
                :class="[
                    'relative grid grid-cols-1 gap-4 p-4 lg:flex-1 lg:min-h-0 lg:items-stretch',
                    hasImaging
                        ? 'lg:grid-cols-[minmax(17rem,0.75fr)_minmax(22rem,1.5fr)_minmax(17rem,0.75fr)]'
                        : 'lg:grid-cols-[minmax(17rem,0.75fr)_minmax(22rem,2.25fr)]'
                ]"
            >
                <div class="flex flex-col gap-4 lg:min-h-0">
                    <div class="shrink-0">
                        <QueryDetails :query-details="project.query" />
                    </div>

                    <Transition name="slidedown" mode="out-in">
                        <template v-if="isProjectUnstaged()">
                            <div class="lg:flex-1 lg:min-h-0">
                                <ProjectStaging
                                    :has-query="!!project.query"
                                    :stageable-trust-ids="stageableTrustIds"
                                    :project-staged="isProjectStaged()"
                                    :staging="stagingProject"
                                    @staged="stageProject"
                                />
                            </div>
                        </template>
                        <template v-else>
                            <div class="lg:flex-1 lg:min-h-0">
                                <ProjectApproval
                                    :approved-trusts="project.approvedTrusts ?? []"
                                    :has-query="!!project.query"
                                    :project-approved="projectApproved"
                                    :approving="approvingProject"
                                    :can-approve="isProjectStaged() || projectApproved"
                                    @approve-project="approveProjectEvent"
                                />
                            </div>
                        </template>
                    </Transition>
                </div>

                <div v-if="hasImaging" class="lg:min-h-0">
                    <ProjectStatus
                        :can-load="projectApproved"
                        :cohort-size="project.query?.totalCohort"
                    />
                </div>

                <!-- No absolute-position or sticky variant either way now: the grid is the
                     page's single flex-1 row, so the cell's height comes from the viewport
                     rather than from whatever sibling card happens to define the row. That
                     holds with the imaging status card present and, on a tabular-only
                     project (FLIP#1071), with nothing in its place. -->
                <div class="lg:min-h-0">
                    <LatestModels />
                </div>
            </div>
        </div>
        <EditProjectDrawer
            :id="project.id"
            :show="editDrawerOpen"
            :name="project.name"
            :users="project.users"
            :project-unstaged="isProjectUnstaged() && !isViewer"
            :description="project.description"
            :dicom-to-nifti="project.dicom_to_nifti ?? true"
            :has-imaging="hasImaging"
            :updating="projectUpdating"
            :owner-id="project.ownerId"
            :owner-email="project.ownerEmail"
            @close="editDrawerOpen = false"
            @save="updateProjectEvent"
        />
    </div>
</template>

<script setup lang="ts">
import { storeToRefs } from "pinia";
import { computed, ref } from "vue";
import { useRoute } from "vue-router";

import AiButton from "@/components/AiButton/AiButton.vue";
import AiGuard from "@/components/AiGuard/AiGuard.vue";
import AiCircledIcon from "@/components/AiIcon/AiCircledIcon.vue";
import AiConfirmModal from "@/components/AiModal/AiConfirmModal.vue";
import { usePermissions } from "@/composables/usePermissions";
import { IStep } from "@/interfaces/steps";
import QueryDetails from "@/partials/cohort-query/QueryDetails.vue";
import LatestModels from "@/partials/models/LatestModels.vue";
import EditProjectDrawer, { IEditProject } from "@/partials/projects/EditProjectDrawer.vue";
import LifecycleTrack from "@/partials/projects/LifecycleTrack.vue";
import ProjectApproval from "@/partials/projects/ProjectApproval.vue";
import ProjectStaging from "@/partials/projects/ProjectStaging.vue";
import ProjectStatus from "@/partials/projects/ProjectStatus.vue";
import { projectHasImaging } from "@/partials/projects/projectType";
import { apiPath, errorSummary } from "@/services/api-path";
import { approveProject,
    editProject,
    ITrustDecisions,
    stageProject as stageProjectWithTrusts,
    unstageProject } from "@/services/project-service";
import { useAuthStore, UserPermissions } from "@/store/auth";
import { useErrorStore } from "@/store/error";
import { useProjectStore } from "@/store/project";
import { Snackbar } from "@/utils/snackbar";

export interface ITrustToStage {
    id: string;
    name: string;
    staged: boolean;
}

const route = useRoute();
// The router guard admits only a UUID here; the page is reused across projects, so read it per call.
const projectId = computed(() => route.params.projectId.toString());
const authStore = useAuthStore();
const errorStore = useErrorStore();
const projectStore = useProjectStore();

const editDrawerOpen = ref(false);
const stagingProject = ref(false);
const unstageProjectOpen = ref(false);
const projectUpdating = ref(false);
const approvingProject = ref(false);
const unstagingProject = ref(false);

// Trust decisions freeze once the project is approved, so the most recent one (sourced server-side from
// project_trust_intersect.decided_at) is the save that approved it — the project-level approval date in the
// lifecycle bar. Undated until then, like the Staged step.
const latestTrustApprovalAt = computed<string | null>(() => {
    if (project?.value?.status !== "APPROVED") return null;

    return (project?.value?.approvedTrusts ?? [])
        .filter(t => t.status !== "PENDING" && t.decidedAt)
        .map(t => t.decidedAt as string)
        .sort()
        .at(-1) ?? null;
});

const steps = computed((): IStep[] => [
    {
        id: "01",
        name: "Project Created",
        completed: true,
        date: project?.value?.creationtimestamp ?? null
    },
    {
        id: "02",
        name: "Cohort Query",
        completed: !!project?.value?.query?.id,
        date: project?.value?.query?.created ?? null
    },
    {
        id: "03",
        name: "Project Staged",
        completed: project?.value?.status !== "UNSTAGED",
        // stagedAt persists after an unstage (it's the most-recent STAGE audit), so only surface it
        // while the project is actually staged — otherwise the now-incomplete step shows a stale date.
        date: project?.value?.status !== "UNSTAGED" ? (project?.value?.stagedAt ?? null) : null
    },
    {
        id: "04",
        name: "Project Approved",
        completed: project?.value?.status === "APPROVED",
        date: latestTrustApprovalAt.value
    }
]);

const emit = defineEmits(["UpdateProject"]);

const { project } = storeToRefs(projectStore);

// Researchers (CanCreateProjects) can edit projects they own — backend
// per-project access checks gate the actual writes. CanManageProjects is
// Admin-only and bypasses the per-project check on the server.
const editProjectPermissions: UserPermissions[] = ["CanCreateProjects"];
const unstageProjectPermissions: UserPermissions[] = ["CanUnstageProjects"];
const { isViewer, canCreateProjects, readsOnlyAsTrustAdmin } = usePermissions();

// Creation-time flag (FLIP#1071). Absent on a hub predating it, which means imaging.
const hasImaging = computed(() => projectHasImaging(project?.value));

const projectApproved = computed(() => {
    return project?.value?.status === "APPROVED";
});

// Stageable = trusts that responded with a usable cohort. Excludes
// late-joiners (not dispatched), never-responded (dispatched but no
// QueryResult), errored (responded with an error blob), and empty
// (responded with 0 records — genuine zero or privacy-suppressed, #519).
// Mirrors the server-side guards in stage_project.py.
const stageableTrustIds = computed<string[] | undefined>(() => {
    const q = project?.value?.query;
    if (!q) return undefined;
    const excluded = new Set([...(q.erroredTrustIds ?? []), ...(q.emptyTrustIds ?? [])]);

    return (q.respondedTrustIds ?? []).filter((id) => !excluded.has(id));
});

const isOwnerOrHasAccess = () => {
    if (!canCreateProjects.value) return false;
    const projectOwner = project?.value?.ownerId;
    const currentUserId = authStore.user?.userId;

    return projectOwner === currentUserId || project?.value?.users?.map(u => u.id).includes(currentUserId as string);
};

// The owner plus every other member: the rows the Project Users list shows. The hub already
// includes the owner in `users`, so count them once whether or not they are there.
const totalUserCount = computed(() => {
    const ownerId = project?.value?.ownerId;

    return (project?.value?.users ?? []).filter(u => u.id !== ownerId).length + 1;
});

const getUserCountMessage = () => {
    return `${totalUserCount.value} ${totalUserCount.value === 1 ? "User" : "Users"}`;
};

const updateProjectEvent = async (update: IEditProject) => {
    projectUpdating.value = true;

    const { name } = { ...project?.value };

    try {
        await editProject(apiPath`/projects/${projectId.value}`, update);

        Snackbar.success({
            title: "Project Updated",
            text: "This project has been updated."
        });

        emit("UpdateProject");
    }
    catch {
        Snackbar.error({
            title: "Unable to update project",
            text: `${name} has not been updated.`
        });

        errorStore.setError();
    }
    editDrawerOpen.value = false;
    projectUpdating.value = false;
};

// The hub's own explanation of a refused save (e.g. another approver finished first). Only 400s are shown
// verbatim — other statuses can carry internal detail.
const getRefusalReason = (error: unknown): string | undefined => {
    const response = (error as { response?: { status?: number, data?: { detail?: unknown } } })?.response;

    if (response?.status !== 400) return undefined;

    return typeof response.data?.detail === "string" ? response.data.detail : undefined;
};

const approveProjectEvent = async (decisions: ITrustDecisions) => {
    approvingProject.value = true;

    const { name } = { ...project?.value };
    // Trusts decide one at a time (FLIP#1258): whether this save approved the project, joined a trust to an
    // approved one, or left every trust declined depends on what was recorded before it.
    const wasApproved = projectApproved.value;
    const declinedNow = new Set(decisions.declined);
    const staged = project?.value?.approvedTrusts ?? [];
    const everyTrustDeclined = staged.length > 0
        && staged.every(t => t.status === "DECLINED" || declinedNow.has(t.id));

    try {
        const response = await approveProject(apiPath`/step/project/${projectId.value}/approve`, decisions);

        if (response.projectStatus === "APPROVED" && !decisions.approved.length) {
            Snackbar.success({
                title: "Trust decisions saved",
                text: `The decision on ${name} has been recorded.`
            });
        }
        else if (response.projectStatus === "APPROVED") {
            // The approval is committed even when imaging could not be started at a trust, so this is a
            // warning, not an error — but it must name the trust, as nothing else will.
            const failed = (response.details ?? []).filter(d => !d.success).map(d => d.trust);
            if (response.successful === false && failed.length) {
                Snackbar.warning({
                    title: wasApproved ? "Trust approved, imaging not started" : "Project approved, imaging not started everywhere",
                    text: `${name} has been approved, but imaging could not be started at ${failed.join(", ")}.`
                });
            }
            else if (wasApproved) {
                Snackbar.success({
                    title: "Trust approved",
                    text: `The newly approved trust joins ${name}.`
                });
            }
            else {
                Snackbar.success({
                    title: "Project Approved",
                    text: `${name} has been approved.`
                });
            }
        }
        else if (response.projectStatus === "STAGED" && everyTrustDeclined) {
            Snackbar.success({
                title: "All trusts declined",
                text: `${name} stays staged. Unstage it to reconsider, or change a decision.`
            });
        }
        else if (response.projectStatus === "STAGED") {
            Snackbar.success({
                title: "Trust decisions saved",
                text: `${name} stays staged until a trust approves it.`
            });
        }
        else {
            throw new Error(`Unexpected project status after saving trust decisions: ${response.projectStatus}`);
        }

        emit("UpdateProject");
    }
    catch (error) {
        console.error("[project page] Saving trust decisions failed:", errorSummary(error));
        Snackbar.error({
            title: "Unable to save trust decisions",
            text: getRefusalReason(error)
                ?? `The trust decisions for ${name} could not be saved. Reload the project to check its status.`
        });

        errorStore.setError();
    }

    approvingProject.value = false;
};

const stageProject = async (trustIds: string[]) => {

    if (stagingProject.value || !trustIds.length) {
        return;
    }

    stagingProject.value = true;

    try {
        await stageProjectWithTrusts(apiPath`/projects/${projectId.value}/stage`, trustIds);
        emit("UpdateProject");
    } catch {
        Snackbar.error({
            title: "Unable to stage project",
            text: "There was a problem staging this project, please try again."
        });
    }

    stagingProject.value = false;

};

const unstageCurrentProject = async () => {
    try {
        if (unstagingProject.value) {
            return;
        }

        unstagingProject.value = true;

        await unstageProject(apiPath`/projects/${projectId.value}/unstage`);

        emit("UpdateProject");

        Snackbar.success({
            title: "Project Unstaged",
            text: "The project has been unstaged."
        });

    } catch {
        Snackbar.error({
            title: "Unable to unstage project",
            text: "There was a problem unstaging this project, please try again."
        });
    }

    unstagingProject.value = false;
    unstageProjectOpen.value = false;
};

const isProjectStaged = () => {
    return project?.value?.status === "STAGED";
};

const isProjectUnstaged = () => {
    return project?.value?.status === "UNSTAGED";
};
</script>

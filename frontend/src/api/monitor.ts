/* eslint-disable @typescript-eslint/no-explicit-any */

import { JobMeta } from '@/pythonTypes';

export const queuesQueryOptions = {
    queryKey: ['monitor', 'queues'],
    queryFn: async () => {
        const response = await fetch('/monitor/queues');
        return response.json() as Promise<{ queues: Record<string, any> }>;
    },
};

export const workersQueryOptions = {
    queryKey: ['monitor', 'workers'],
    queryFn: async () => {
        const response = await fetch('/monitor/workers');
        return response.json() as Promise<{ workers: Record<string, any> }>;
    },
};

export const jobsQueryOptions = {
    queryKey: ['monitor', 'jobs'],
    queryFn: async () => {
        const response = await fetch('/monitor/jobs');
        return response.json() as Promise<
            Array<{ q_name: string; job_id: string; meta: JobMeta }>
        >;
    },
};

export interface LiveProgress {
    stage?: string;
    plugin?: string | null;
    current_album?: string | null;
    current_file?: string | null;
    destination?: string | null;
    operation?: string;
    match_policy?: 'matched' | 'existing_tags';
    match_score?: number | null;
    fallback_reason?: string | null;
    files_total?: number;
    batch_files_total?: number;
    batch_files_processed?: number;
    files_scanned?: number;
    files_valid?: number;
    files_unreadable?: number;
    files_processing_total?: number;
    files_processed?: number;
    tags_written?: number;
    elapsed_seconds: number;
    stage_elapsed_seconds: number;
    updated_at?: number;
    percent?: number | null;
    remaining_files?: number | null;
    eta_seconds?: number | null;
    error?: string | null;
    events?: { time: number; message: string; plugin?: string | null }[];
}

export interface ActivityJob {
    job_id: string;
    queue: string;
    folder?: string | null;
    kind: string;
    status: string;
    started_at?: string | null;
    ended_at?: string | null;
    progress: LiveProgress;
    error?: string | null;
}

export interface QueueActivity {
    name: string;
    queued: number;
    active: number;
    finished: number;
    failed: number;
    workers: number;
    eta_seconds: number | null;
    average_job_seconds: number | null;
    eta_samples: number;
}

export interface ProcessingActivity {
    updated_at: number;
    queues: QueueActivity[];
    active: ActivityJob[];
    recent: ActivityJob[];
    workers: {
        name: string;
        state: string;
        queues: string[];
        successful: number;
        failed: number;
        heartbeat?: string | null;
    }[];
}

export const activityQueryOptions = {
    queryKey: ['monitor', 'activity'],
    queryFn: async (): Promise<ProcessingActivity> => {
        const response = await fetch('/monitor/activity');
        return response.json() as Promise<ProcessingActivity>;
    },
    refetchInterval: 2000,
    staleTime: 1000,
};

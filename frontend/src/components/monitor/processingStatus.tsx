import {
    Accordion,
    AccordionDetails,
    AccordionSummary,
    Alert,
    Box,
    Button,
    Card,
    CardContent,
    Chip,
    LinearProgress,
    Stack,
    Typography,
} from '@mui/material';
import { useQuery } from '@tanstack/react-query';

import { ActivityJob, activityQueryOptions } from '@/api/monitor';

function duration(seconds?: number | null) {
    if (seconds == null || !Number.isFinite(seconds)) return 'Estimating…';
    const value = Math.max(0, Math.round(seconds));
    if (value < 60) return `${value}s`;
    if (value < 3600) return `${Math.floor(value / 60)}m ${value % 60}s`;
    return `${Math.floor(value / 3600)}h ${Math.floor((value % 3600) / 60)}m`;
}

function Metric({ label, value }: { label: string; value: string | number }) {
    return (
        <Box>
            <Typography variant="caption" color="text.secondary">
                {label}
            </Typography>
            <Typography variant="body1" fontWeight={600}>
                {value}
            </Typography>
        </Box>
    );
}

function matchLabel(job: ActivityJob) {
    if (job.progress.match_policy === 'existing_tags')
        return 'Existing tags retained';
    if (job.progress.match_policy === 'matched') {
        return `Metadata match ${Math.round((job.progress.match_score ?? 0) * 100)}%`;
    }
    return null;
}

function JobCard({ job }: { job: ActivityJob }) {
    const progress = job.progress;
    const sinceUpdate = progress.updated_at
        ? Math.max(0, Date.now() / 1000 - progress.updated_at)
        : 0;
    return (
        <Card variant="outlined">
            <CardContent>
                <Stack
                    direction="row"
                    spacing={1}
                    alignItems="center"
                    flexWrap="wrap"
                    useFlexGap
                >
                    <Chip
                        size="small"
                        color={job.queue === 'import' ? 'primary' : 'secondary'}
                        label={
                            job.queue === 'import'
                                ? 'Importing'
                                : 'Scanning / matching'
                        }
                    />
                    <Typography
                        variant="h6"
                        sx={{ overflowWrap: 'anywhere', flex: 1 }}
                    >
                        {progress.current_album ||
                            job.folder?.split('/').filter(Boolean).at(-1) ||
                            'Starting job'}
                    </Typography>
                    {sinceUpdate > 30 && (
                        <Chip
                            size="small"
                            label={`Last update ${duration(sinceUpdate)} ago`}
                        />
                    )}
                </Stack>
                {matchLabel(job) && (
                    <Typography
                        variant="body2"
                        color="text.secondary"
                        sx={{ mt: 1 }}
                    >
                        {matchLabel(job)}
                        {progress.fallback_reason
                            ? ` · ${progress.fallback_reason}`
                            : ''}
                    </Typography>
                )}
                <Typography variant="body1" fontWeight={600} sx={{ mt: 1 }}>
                    {progress.stage || 'Starting'}
                    {progress.plugin ? ` · ${progress.plugin}` : ''}
                </Typography>
                <Typography
                    variant="body2"
                    color="text.secondary"
                    sx={{ overflowWrap: 'anywhere', mb: 2 }}
                >
                    {job.folder}
                </Typography>
                {progress.batch_files_total != null && (
                    <Typography variant="body2" fontWeight={600} sx={{ mb: 1 }}>
                        Inbox batch: {progress.batch_files_processed ?? 0} /{' '}
                        {progress.batch_files_total} tracks moved
                    </Typography>
                )}
                <LinearProgress
                    variant={
                        progress.percent == null
                            ? 'indeterminate'
                            : 'determinate'
                    }
                    value={progress.percent ?? 0}
                    aria-label="Current phase progress"
                />
                <Stack
                    direction="row"
                    justifyContent="space-between"
                    sx={{ mt: 0.5, mb: 2 }}
                >
                    <Typography variant="caption">
                        {progress.percent == null
                            ? 'Working'
                            : `${Math.round(progress.percent)}% of current phase`}
                    </Typography>
                    <Typography variant="caption">
                        Phase ETA: {duration(progress.eta_seconds)}
                    </Typography>
                </Stack>
                <Box
                    sx={{
                        display: 'grid',
                        gridTemplateColumns:
                            'repeat(auto-fit, minmax(145px, 1fr))',
                        gap: 2,
                    }}
                >
                    <Metric
                        label="Audio files read"
                        value={`${progress.files_scanned ?? 0} / ${progress.files_total ?? 'counting…'}`}
                    />
                    <Metric
                        label="Valid audio tracks"
                        value={progress.files_valid ?? 0}
                    />
                    <Metric
                        label="Files processed in this album"
                        value={`${progress.files_processed ?? 0} / ${progress.files_processing_total ?? '—'}`}
                    />
                    <Metric
                        label="Files left in this phase"
                        value={progress.remaining_files ?? '—'}
                    />
                    <Metric
                        label="Tracks with tags written"
                        value={progress.tags_written ?? 0}
                    />
                    <Metric
                        label="Elapsed"
                        value={duration(progress.elapsed_seconds)}
                    />
                    <Metric
                        label="Time in current stage"
                        value={duration(progress.stage_elapsed_seconds)}
                    />
                    {!!progress.files_unreadable && (
                        <Metric
                            label="Unreadable files skipped"
                            value={progress.files_unreadable}
                        />
                    )}
                </Box>
                {progress.current_file && (
                    <Box sx={{ mt: 2 }}>
                        <Typography variant="caption" color="text.secondary">
                            Current / latest audio file
                        </Typography>
                        <Typography
                            variant="body2"
                            sx={{
                                fontFamily: 'monospace',
                                overflowWrap: 'anywhere',
                            }}
                        >
                            {progress.current_file}
                        </Typography>
                    </Box>
                )}
                {progress.destination && (
                    <Box sx={{ mt: 1 }}>
                        <Typography variant="caption" color="text.secondary">
                            Destination · {progress.operation || 'import'}
                        </Typography>
                        <Typography
                            variant="body2"
                            sx={{
                                fontFamily: 'monospace',
                                overflowWrap: 'anywhere',
                            }}
                        >
                            {progress.destination}
                        </Typography>
                    </Box>
                )}
                {job.error && (
                    <Alert severity="error" sx={{ mt: 2 }}>
                        {job.error}
                    </Alert>
                )}
                {!!progress.events?.length && (
                    <Accordion disableGutters elevation={0} sx={{ mt: 1 }}>
                        <AccordionSummary>
                            <Typography variant="body2">
                                Recent processing stages
                            </Typography>
                        </AccordionSummary>
                        <AccordionDetails>
                            <Stack spacing={0.5}>
                                {[...progress.events]
                                    .reverse()
                                    .map((event, index) => (
                                        <Typography
                                            key={`${event.time}-${index}`}
                                            variant="caption"
                                        >
                                            {new Date(
                                                event.time * 1000
                                            ).toLocaleTimeString()}{' '}
                                            · {event.message}
                                            {event.plugin
                                                ? ` · ${event.plugin}`
                                                : ''}
                                        </Typography>
                                    ))}
                            </Stack>
                            <Typography
                                variant="caption"
                                color="text.secondary"
                            >
                                Job {job.job_id}
                            </Typography>
                        </AccordionDetails>
                    </Accordion>
                )}
            </CardContent>
        </Card>
    );
}

export function ProcessingStatus() {
    const { data, error, isFetching, refetch } = useQuery(activityQueryOptions);
    return (
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            <Stack
                direction="row"
                alignItems="center"
                justifyContent="space-between"
                spacing={2}
            >
                <Box>
                    <Typography variant="h5">Live processing</Typography>
                    <Typography variant="caption" color="text.secondary">
                        Refreshes automatically
                        {data
                            ? ` · Updated ${new Date(data.updated_at * 1000).toLocaleTimeString()}`
                            : ''}
                    </Typography>
                </Box>
                <Button
                    size="small"
                    onClick={() => {
                        void refetch();
                    }}
                    disabled={isFetching}
                >
                    Refresh
                </Button>
            </Stack>
            {error && (
                <Alert severity="warning">
                    Could not load live progress. Retrying automatically.
                </Alert>
            )}
            {!data && !error && (
                <LinearProgress aria-label="Loading processing status" />
            )}
            {data && (
                <>
                    <Box
                        sx={{
                            display: 'grid',
                            gridTemplateColumns:
                                'repeat(auto-fit, minmax(235px, 1fr))',
                            gap: 2,
                        }}
                    >
                        {data.queues.map((queue) => (
                            <Card variant="outlined" key={queue.name}>
                                <CardContent>
                                    <Typography variant="h6">
                                        {queue.name === 'import'
                                            ? 'Imports'
                                            : 'Scanning and matching'}
                                    </Typography>
                                    <Typography variant="h4" sx={{ my: 1 }}>
                                        {queue.queued + queue.active}{' '}
                                        <Typography
                                            component="span"
                                            color="text.secondary"
                                        >
                                            jobs left
                                        </Typography>
                                    </Typography>
                                    <Typography variant="body2">
                                        {queue.active} running · {queue.queued}{' '}
                                        waiting · {queue.workers} workers
                                    </Typography>
                                    <Typography variant="body2" sx={{ mt: 1 }}>
                                        Approximate queue ETA:{' '}
                                        {queue.queued + queue.active === 0
                                            ? 'Complete'
                                            : duration(queue.eta_seconds)}
                                    </Typography>
                                    <Typography
                                        variant="caption"
                                        color="text.secondary"
                                    >
                                        {queue.eta_seconds == null
                                            ? 'ETA appears after enough jobs finish.'
                                            : `Based on ${queue.eta_samples} recent jobs; metadata services and plugins can change the estimate.`}
                                    </Typography>
                                    <Typography variant="body2" sx={{ mt: 1 }}>
                                        {queue.finished} finished ·{' '}
                                        {queue.failed} failed
                                    </Typography>
                                </CardContent>
                            </Card>
                        ))}
                    </Box>
                    {data.active.map((job) => (
                        <JobCard key={job.job_id} job={job} />
                    ))}
                    {data.active.length === 0 && (
                        <Alert severity="info">
                            {data.queues.some((queue) => queue.queued > 0)
                                ? 'Jobs are queued. Waiting for an available worker.'
                                : 'No audio files are processing. Both queues are idle.'}
                        </Alert>
                    )}
                    <Typography variant="body2" color="text.secondary">
                        Workers:{' '}
                        {
                            data.workers.filter(
                                (worker) => worker.state === 'busy'
                            ).length
                        }{' '}
                        busy / {data.workers.length} registered ·{' '}
                        {
                            data.workers.filter(
                                (worker) => worker.state === 'suspended'
                            ).length
                        }{' '}
                        paused
                    </Typography>
                    {!!data.recent.length && (
                        <Accordion defaultExpanded disableGutters>
                            <AccordionSummary>
                                <Typography variant="h6">
                                    Recent activity
                                </Typography>
                            </AccordionSummary>
                            <AccordionDetails>
                                <Stack spacing={1.5}>
                                    {data.recent.map((job) => (
                                        <Box
                                            key={job.job_id}
                                            sx={{
                                                borderBottom: 1,
                                                borderColor: 'divider',
                                                pb: 1,
                                            }}
                                        >
                                            <Stack
                                                direction="row"
                                                spacing={1}
                                                alignItems="center"
                                            >
                                                <Chip
                                                    size="small"
                                                    color={
                                                        job.error
                                                            ? 'warning'
                                                            : 'default'
                                                    }
                                                    label={
                                                        job.progress.stage ||
                                                        job.status
                                                    }
                                                />
                                                <Typography
                                                    variant="body2"
                                                    fontWeight={600}
                                                    sx={{
                                                        overflowWrap:
                                                            'anywhere',
                                                    }}
                                                >
                                                    {job.folder
                                                        ?.split('/')
                                                        .filter(Boolean)
                                                        .at(-1) || job.job_id}
                                                </Typography>
                                            </Stack>
                                            <Typography
                                                variant="caption"
                                                color="text.secondary"
                                                sx={{
                                                    overflowWrap: 'anywhere',
                                                    display: 'block',
                                                    mt: 0.5,
                                                }}
                                            >
                                                {job.folder} ·{' '}
                                                {matchLabel(job)
                                                    ? `${matchLabel(job)} · `
                                                    : ''}
                                                {duration(
                                                    job.progress.elapsed_seconds
                                                )}
                                                {job.ended_at
                                                    ? ` · ${new Date(job.ended_at).toLocaleTimeString()}`
                                                    : ''}
                                            </Typography>
                                            {job.error && (
                                                <Typography
                                                    variant="body2"
                                                    color="error"
                                                >
                                                    {job.error}
                                                </Typography>
                                            )}
                                        </Box>
                                    ))}
                                </Stack>
                            </AccordionDetails>
                        </Accordion>
                    )}
                </>
            )}
        </Box>
    );
}

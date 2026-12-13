import type { View } from '@/components/useNavigation';

interface Step {
  readonly view?: View;
  readonly targets?: readonly string[];
  readonly title: string;
  readonly notes: readonly string[];
}

/** Standalone steps preview workspace views without changing the saved route. */
export const standaloneSteps: readonly Step[] = [
  {
    view: 'overview',
    targets: ['overview'],
    title: 'Read the overview',
    notes: [
      'Execution time is the mean time per measured batch. Speedup divides the baseline time by the selected time. Read the baseline label: it may be direct Sequential or a one-worker process pool.',
      'CPU usage is sampled across the process tree. 100% equals one logical core, so multiple busy cores can exceed 100%. Scaling efficiency shows how close speedup comes to ideal scaling for that worker count.',
      'Use the charts to see where time stops falling or CPU usage rises. Missing measurements appear as unavailable.',
    ],
  },
  {
    view: 'experiments',
    targets: ['dataset'],
    title: 'Choose a dataset',
    notes: [
      'Import a folder of JPEG or PNG images, or select an existing registration by name and image count.',
      'Use the same dataset across worker configurations. Changing the images or the amount of work makes timing comparisons harder to interpret.',
    ],
  },
  {
    view: 'experiments',
    targets: ['mode'],
    title: 'Choose an execution mode',
    notes: [
      'Benchmark compares performance across worker counts. Manual processes images once with a worker count you choose.',
      'Adaptive evaluates candidate configurations before selecting a worker count. Reuse uses a compatible saved calibration to avoid repeating that evaluation.',
    ],
  },
  {
    view: 'experiments',
    targets: ['processing'],
    title: 'Set the image transformation',
    notes: [
      'Benchmark and Manual offer Grayscale (default), RGB, Gaussian Blur, and Edge Detection. Width and height set the output size before any filter runs.',
      'Gaussian Blur uses a fixed 2 px radius and needs extra worker memory. Edge Detection highlights local contrast in grayscale and keeps the outer border.',
      'Keep the transformation and output size fixed across configurations. Adaptive uses Grayscale and Reuse uses its saved calibration.',
    ],
  },
  {
    view: 'experiments',
    targets: ['workers', 'mode'],
    title: 'Choose worker counts',
    notes: [
      'Benchmark offers presets and custom worker counts, subject to the displayed limits and host capacity.',
      'Direct Sequential runs in the controller. A one-worker pool starts a separate process. More workers can increase CPU and memory usage and reduce responsiveness without making the job faster.',
    ],
  },
  {
    view: 'experiments',
    targets: ['plan', 'mode'],
    title: 'Review the benchmark plan',
    notes: [
      'Check the run plan for the dataset, dimensions, configurations, warm-up batches, and measured repetitions. Warm-ups are excluded from the reported timing statistics.',
      'Sequential comparison adds a direct baseline and checks decoded output parity outside processing time. Quick test allows fewer repetitions for a functional check. Use standard benchmarking for representative timings.',
    ],
  },
  {
    view: 'experiments',
    targets: ['execution'],
    title: 'Follow execution',
    notes: [
      'Benchmark progress counts completed batches, including warm-ups. Manual, Adaptive, and Reuse show live worker observations and confirmed outcomes. Open Operational runs from Benchmark mode to see the monitor.',
      'Retained snapshots can expire. Missing or incomplete telemetry limits what can be confirmed about individual workers or unacknowledged work.',
    ],
  },
  {
    view: 'compare',
    targets: ['compare', 'compare-empty'],
    title: 'Compare measured results',
    notes: [
      'Check the saved dataset, operation, and recorded host before comparing worker counts. Read mean execution time alongside speedup, CPU, and sampled memory.',
      'Check decoded-output coverage and parity where available. A fast result alone gives no evidence that the outputs agree.',
    ],
  },
  {
    view: 'history',
    targets: ['history'],
    title: 'Find a previous experiment',
    notes: [
      'Search the current page by dataset name or run ID, or filter by status. Select a run, then use Compare this run to open its exact comparison. Full run identity and raw evidence remain available in the inspector.',
    ],
  },
  {
    view: 'api',
    targets: ['api'],
    title: 'Check the local API',
    notes: [
      'API Diagnostics shows whether the local service and read-only endpoints respond. HTTP status identifies the outcome and time to headers measures the response from the browser.',
      'Use these checks to investigate connectivity. Measure image-processing performance in Benchmark and Compare.',
    ],
  },
];

const docs = 'https://github.com/Yoruxyv/tachyron/blob/main/docs/';
export const deploymentGuide = {
  label: 'Deployment setup guide',
  href: docs + 'deployment-launcher.md',
};

const unlock: Step = {
  title: 'Unlock Distributed',
  notes: [
    'For a managed deployment, choose Reopen a managed dashboard in Quick Launch if your session cannot be restored. You can also run open-dashboard with the original launcher options.',
    'On an older deployment, open Distributed and enter the operator token from its private operator.token file.',
  ],
};

const result: Step = {
  title: 'Verify a committed result',
  notes: [
    'In Distributed → Overview, find a succeeded row under Observed task outcomes and choose Verify and download. The API checks the committed grayscale PNG before returning it.',
  ],
};

/** Distributed guidance leaves the current view and operator session in place. */
export const distributedGuides: Record<
  'batch' | 'stream',
  {
    readonly title: string;
    readonly intro: string;
    readonly guide: { readonly label: string; readonly href: string };
    readonly steps: readonly Step[];
  }
> = {
  batch: {
    title: 'Quick Start for distributed batch',
    intro:
      'Run the dataset configured for this project and verify a grayscale result.',
    guide: {
      label: 'Batch operator guide',
      href: docs + 'distributed-batch.md',
    },
    steps: [
      unlock,
      {
        title: 'Start the configured batch',
        notes: [
          'The operator selects the input folder during setup. In Distributed → Overview, choose Start or resume batch to admit that dataset.',
        ],
      },
      result,
    ],
  },
  stream: {
    title: 'Quick Start for distributed stream',
    intro:
      'Offer an approved image, start the consumer, and verify its result.',
    guide: {
      label: 'Stream operator guide',
      href: docs + 'distributed-stream.md',
    },
    steps: [
      unlock,
      {
        title: 'Offer an approved image',
        notes: [
          'In Distributed → Stream, select an approved input and choose Offer event. Record the event UUID and generation. An accepted sequence confirms broker ingress.',
          'Choose Start consumer to process the event. Use Stream activity to follow delivery and check the logical outcome.',
        ],
      },
      result,
    ],
  },
};

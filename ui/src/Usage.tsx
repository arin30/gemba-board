// The Measures page of the area "Usage": how much of the AI plans the factory uses, and whether a plan runs out.
// GET /api/measures/usage gives the data (measures_routes.py, api_usage).
import { Stack } from "@atlaskit/primitives/compiled";
import type * as api from "./api";
import { BarCharts, Charts, Numbers, Summary } from "./MeasureParts";

export default function Usage({ data }: { data: api.UsageMeasures }) {
  return (
    <Stack space="space.300">
      <Summary headline={data.headline} detail={data.detail} tone={data.tone} />
      <Numbers numbers={data.numbers} />
      <Charts charts={data.charts} />
      <BarCharts charts={data.bars} />
    </Stack>
  );
}

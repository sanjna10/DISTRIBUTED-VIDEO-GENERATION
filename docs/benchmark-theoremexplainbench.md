# TheoremExplainBench results

Sample: 24 theorems, stratified (subject x difficulty). Generator: Claude Haiku 5.5. Judge: claude-sonnet-5-5.
Our judge reimplements the paper's rubric with Claude (paper: GPT-4o + Gemini 2.0 Flash), so scores are comparable in method, not identical. Success = every scene rendered; our repair budget is 2 retries per scene (paper: 5).

| System | Success | accuracy_depth | visual_relevance | logical_flow | element_layout | visual_consistency | overall | $/video | latency s |
|---|---|---|---|---|---|---|---|---|---|
| **mathvid, critic off** (n=24, judged 24) | 100.0% | 0.69 | 0.74 | 0.80 | 0.66 | 0.73 | 0.72 | 0.024 | 499 |
| **mathvid, critic on** (n=24, judged 24) | 100.0% | 0.69 | 0.76 | 0.80 | 0.68 | 0.73 | 0.73 | 0.032 | 943 |
| TheoremExplainAgent (o3-mini) (paper) | 93.8% | 0.76 | 0.76 | 0.89 | 0.61 | 0.88 | 0.77 | 1.16 | 1680 |
| TheoremExplainAgent (GPT-4o) (paper) | 55.0% | 0.79 | 0.79 | 0.89 | 0.59 | 0.87 | 0.78 | - | - |
| Human-made Manim videos (paper) | - | 0.80 | 0.81 | 0.70 | 0.73 | 0.87 | 0.77 | - | - |

## By difficulty and subject (overall score, success rate)

| Arm | Group | n | Success | Overall |
|---|---|---|---|---|
| critic_off | Easy | 8 | 100% | 0.711 |
| critic_off | Hard | 8 | 100% | 0.749 |
| critic_off | Medium | 8 | 100% | 0.712 |
| critic_off | chemistry | 6 | 100% | 0.708 |
| critic_off | comp_sci | 6 | 100% | 0.733 |
| critic_off | math | 6 | 100% | 0.722 |
| critic_off | physics | 6 | 100% | 0.734 |
| critic_on | Easy | 8 | 100% | 0.69 |
| critic_on | Hard | 8 | 100% | 0.754 |
| critic_on | Medium | 8 | 100% | 0.735 |
| critic_on | chemistry | 6 | 100% | 0.711 |
| critic_on | comp_sci | 6 | 100% | 0.739 |
| critic_on | math | 6 | 100% | 0.715 |
| critic_on | physics | 6 | 100% | 0.741 |

## Critic ablation (paired by theorem)

- pairs: 24; mean overall off 0.724 vs on 0.726 (mean difference +0.002, on better in 14, worse in 10, tied in 0)
- accuracy_depth: off 0.695 → on 0.685
- visual_relevance: off 0.744 → on 0.760
- logical_flow: off 0.804 → on 0.803
- element_layout: off 0.662 → on 0.677
- visual_consistency: off 0.734 → on 0.732

Throughput: 48 videos in 1072s of wall-clock time (22s per video with jobs running concurrently).
Latency for mathvid is per job while all jobs were queued at once (critic-on jobs queued behind critic-off ones), so it is not a single-job latency; throughput is the comparable number. The paper's 1680 s is one job at a time.

## Critic ablation on identical storyboards (scene level, blind)

Each of the 27 scenes the critic repaired was judged twice, original and repaired render, in random order, each call seeing one version only.

- element_layout: 0.620 → 0.671 (+0.051; better 16, worse 6, same 5; paired permutation p=0.012)
- visual_relevance: 0.720 → 0.748 (+0.028; better 9, worse 4, same 14; paired permutation p=0.040)

Judge noise: re-judging 8 videos moved the overall score by 0.018 on average, so differences under about 0.01 between 24-video means are not meaningful.
Judge cost: $1.49 for 48 videos.

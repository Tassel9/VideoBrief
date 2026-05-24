# Patent Evidence Paired Significance

## Wilcoxon Continuous Metrics

### etc_aware | S3
- wd=0, ws=0.0, SR: n=2, p=1, median_delta=0.25, better=tie
- wd=0, ws=0.0, collision_rate: n=2, p=1, median_delta=0, better=tie
- wd=0, ws=0.0, replan_rate: n=2, p=1, median_delta=-0.1599, better=tie
- wd=0, ws=0.0, replan_time_ms: n=2, p=1, median_delta=-7519, better=tie
- wd=0, ws=0.0, total_time_ms: n=2, p=1, median_delta=-1.499e+04, better=tie
- wd=0, ws=0.0, trigger_count: n=2, p=1, median_delta=-297.2, better=tie

### etc_blind | S3
- wd=0, ws=0.0, SR: n=2, p=1, median_delta=0.75, better=tie
- wd=0, ws=0.0, collision_rate: n=1, p=1, median_delta=-0.5, better=tie
- wd=0, ws=0.0, replan_rate: n=2, p=1, median_delta=-0.179, better=tie
- wd=0, ws=0.0, replan_time_ms: n=2, p=1, median_delta=-6377, better=tie
- wd=0, ws=0.0, total_time_ms: n=2, p=1, median_delta=-1.163e+04, better=tie
- wd=0, ws=0.0, trigger_count: n=2, p=1, median_delta=-291.6, better=tie

### full_combo | S3
- wd=0, ws=0.0, SR: n=2, p=1, median_delta=0.25, better=tie
- wd=0, ws=0.0, collision_rate: n=2, p=1, median_delta=0, better=tie
- wd=0, ws=0.0, replan_rate: n=2, p=1, median_delta=-0.1583, better=tie
- wd=0, ws=0.0, replan_time_ms: n=2, p=1, median_delta=-6333, better=tie
- wd=0, ws=0.0, total_time_ms: n=2, p=1, median_delta=-1.377e+04, better=tie
- wd=0, ws=0.0, trigger_count: n=2, p=1, median_delta=-292.4, better=tie

### hierarchy_trigger | S3
- wd=0, ws=0.0, SR: n=0, p=1, median_delta=0, better=tie
- wd=0, ws=0.0, collision_rate: n=0, p=1, median_delta=0, better=tie
- wd=0, ws=0.0, replan_rate: n=2, p=1, median_delta=0.01661, better=tie
- wd=0, ws=0.0, replan_time_ms: n=2, p=1, median_delta=508.5, better=tie
- wd=0, ws=0.0, total_time_ms: n=2, p=1, median_delta=2839, better=tie
- wd=0, ws=0.0, trigger_count: n=2, p=1, median_delta=6.75, better=tie
- wd=90, ws=4.0, SR: n=1, p=1, median_delta=-0.25, better=tie
- wd=90, ws=4.0, collision_rate: n=1, p=1, median_delta=0.25, better=tie
- wd=90, ws=4.0, replan_rate: n=2, p=1, median_delta=0.01045, better=tie
- wd=90, ws=4.0, replan_time_ms: n=2, p=1, median_delta=278.8, better=tie
- wd=90, ws=4.0, total_time_ms: n=2, p=1, median_delta=1528, better=tie
- wd=90, ws=4.0, trigger_count: n=2, p=1, median_delta=3.75, better=tie

### wind_event | S3
- wd=0, ws=0.0, SR: n=1, p=1, median_delta=-0.5, better=tie
- wd=0, ws=0.0, collision_rate: n=1, p=1, median_delta=0.5, better=tie
- wd=0, ws=0.0, replan_rate: n=2, p=1, median_delta=0.02076, better=tie
- wd=0, ws=0.0, replan_time_ms: n=2, p=1, median_delta=44.57, better=tie
- wd=0, ws=0.0, total_time_ms: n=2, p=1, median_delta=-2149, better=tie
- wd=0, ws=0.0, trigger_count: n=2, p=1, median_delta=-0.75, better=tie
- wd=90, ws=4.0, SR: n=1, p=1, median_delta=0.25, better=tie
- wd=90, ws=4.0, collision_rate: n=1, p=1, median_delta=-0.25, better=tie
- wd=90, ws=4.0, replan_rate: n=2, p=1, median_delta=-0.000111, better=tie
- wd=90, ws=4.0, replan_time_ms: n=2, p=1, median_delta=152.3, better=tie
- wd=90, ws=4.0, total_time_ms: n=2, p=1, median_delta=1310, better=tie
- wd=90, ws=4.0, trigger_count: n=2, p=1, median_delta=1.5, better=tie

### wind_periodic | S3
- wd=0, ws=0.0, SR: n=0, p=1, median_delta=0, better=tie
- wd=0, ws=0.0, collision_rate: n=0, p=1, median_delta=0, better=tie
- wd=0, ws=0.0, replan_rate: n=1, p=1, median_delta=0.00162, better=tie
- wd=0, ws=0.0, replan_time_ms: n=2, p=1, median_delta=1187, better=tie
- wd=0, ws=0.0, total_time_ms: n=2, p=1, median_delta=1218, better=tie
- wd=0, ws=0.0, trigger_count: n=1, p=1, median_delta=4.875, better=tie

## Paired Binary Success/Collision

### etc_aware | S3
- wd=0, ws=0.0, collision: discordant=8, A_wins=4, B_wins=4, p=1, better=tie
- wd=0, ws=0.0, success: discordant=6, A_wins=4, B_wins=2, p=0.6875, better=tie

### etc_blind | S3
- wd=0, ws=0.0, collision: discordant=4, A_wins=4, B_wins=0, p=0.125, better=tie
- wd=0, ws=0.0, success: discordant=6, A_wins=6, B_wins=0, p=0.03125, better=A

### full_combo | S3
- wd=0, ws=0.0, collision: discordant=8, A_wins=4, B_wins=4, p=1, better=tie
- wd=0, ws=0.0, success: discordant=6, A_wins=4, B_wins=2, p=0.6875, better=tie

### hierarchy_trigger | S3
- wd=0, ws=0.0, collision: discordant=0, A_wins=0, B_wins=0, p=1, better=tie
- wd=0, ws=0.0, success: discordant=0, A_wins=0, B_wins=0, p=1, better=tie
- wd=90, ws=4.0, collision: discordant=1, A_wins=0, B_wins=1, p=1, better=tie
- wd=90, ws=4.0, success: discordant=1, A_wins=0, B_wins=1, p=1, better=tie

### wind_event | S3
- wd=0, ws=0.0, collision: discordant=2, A_wins=0, B_wins=2, p=0.5, better=tie
- wd=0, ws=0.0, success: discordant=2, A_wins=0, B_wins=2, p=0.5, better=tie
- wd=90, ws=4.0, collision: discordant=1, A_wins=1, B_wins=0, p=1, better=tie
- wd=90, ws=4.0, success: discordant=1, A_wins=1, B_wins=0, p=1, better=tie

### wind_periodic | S3
- wd=0, ws=0.0, collision: discordant=0, A_wins=0, B_wins=0, p=1, better=tie
- wd=0, ws=0.0, success: discordant=4, A_wins=2, B_wins=2, p=1, better=tie

## Bootstrap 95% Confidence Intervals

### full_combo | S3
- wd=0, ws=0.0, SR: mean_delta=0.25, CI95=[-0.5, 1], better_by_ci=tie
- wd=0, ws=0.0, collision_rate: mean_delta=0, CI95=[-1, 1], better_by_ci=tie
- wd=0, ws=0.0, cross_track_drift: mean_delta=0.008186, CI95=[0, 0.01637], better_by_ci=tie
- wd=0, ws=0.0, replan_rate: mean_delta=-0.1583, CI95=[-0.1804, -0.1362], better_by_ci=A
- wd=0, ws=0.0, total_time_ms: mean_delta=-1.377e+04, CI95=[-2.961e+04, 2061], better_by_ci=tie

### wind_event | S3
- wd=0, ws=0.0, SR: mean_delta=-0.5, CI95=[-1, 0], better_by_ci=tie
- wd=0, ws=0.0, collision_rate: mean_delta=0.5, CI95=[0, 1], better_by_ci=tie
- wd=0, ws=0.0, cross_track_drift: mean_delta=0.000463, CI95=[-0.01545, 0.01637], better_by_ci=tie
- wd=0, ws=0.0, replan_rate: mean_delta=0.02076, CI95=[-0.01247, 0.05398], better_by_ci=tie
- wd=0, ws=0.0, total_time_ms: mean_delta=-2149, CI95=[-2425, -1872], better_by_ci=A
- wd=90, ws=4.0, SR: mean_delta=0.25, CI95=[0, 0.5], better_by_ci=tie
- wd=90, ws=4.0, collision_rate: mean_delta=-0.25, CI95=[-0.5, 0], better_by_ci=tie
- wd=90, ws=4.0, cross_track_drift: mean_delta=-0.02059, CI95=[-0.03399, -0.00718], better_by_ci=A
- wd=90, ws=4.0, replan_rate: mean_delta=-0.000111, CI95=[-0.009834, 0.009612], better_by_ci=tie
- wd=90, ws=4.0, total_time_ms: mean_delta=1310, CI95=[1179, 1442], better_by_ci=B

//! Curves that bend a sound, and the parts that do it.

use std::f64::consts::PI;

use crate::filter::Both;

/// Points of a curve on each octave.
const PARTS: usize = 4;

/// A curve through points, for any size of sound: points lie closer the smaller it is. From 0 to `first` and between
/// each two points it is a cubic that also has the slope told there. Past the last point it goes on straight.
#[derive(Clone, Debug, PartialEq)]
pub struct Curve {
    first: f64,
    /// One over it.
    each: f64,
    /// Four numbers of a cubic for each stretch, for a sound above 0 and below it.
    up: Vec<[f64; 4]>,
    down: Vec<[f64; 4]>,
    /// The area under it from 0 to where each stretch begins.
    areas: [Vec<f64>; 2],
}

/// Where the points of a curve of so many octaves lie, on one side of 0.
pub fn points(first: f64, octaves: usize) -> Vec<f64> {
    (0..=octaves * PARTS)
        .map(|i| first * f64::powi(2.0, (i / PARTS) as i32) * (1.0 + (i % PARTS) as f64 / PARTS as f64))
        .collect()
}

impl Curve {
    /// `at`: the curve's value and slope anywhere.
    pub fn new(first: f64, octaves: usize, at: impl Fn(f64) -> [f64; 2]) -> Curve {
        let side = |sign: f64| points(first, octaves).iter().map(|x| at(sign * x)).collect::<Vec<_>>();
        Curve::through(first, at(0.0), &side(1.0), &side(-1.0))
    }

    /// From its value and slope at 0, and at each of its `points` above 0 and below it.
    pub fn through(first: f64, middle: [f64; 2], up: &[[f64; 2]], down: &[[f64; 2]]) -> Curve {
        let side = |sign: f64, known: &[[f64; 2]]| {
            assert_eq!(known.len() % PARTS, 1, "a curve has {PARTS} points on each octave, and one more");
            let points: Vec<f64> = std::iter::once(0.0).chain(points(first, known.len() / PARTS)).collect();
            let known: Vec<[f64; 2]> = std::iter::once(middle).chain(known.iter().copied()).collect();
            let mut stretches: Vec<[f64; 4]> = points
                .windows(2)
                .zip(known.windows(2))
                .map(|(x, two)| {
                    let wide = sign * (x[1] - x[0]);
                    let ([y0, d0], [y1, d1]) = (two[0], two[1]);
                    let (d0, d1) = (d0 * wide, d1 * wide);
                    [y0, d0, 3.0 * (y1 - y0) - 2.0 * d0 - d1, 2.0 * (y0 - y1) + d0 + d1]
                })
                .collect();
            let [y, slope] = known[known.len() - 1];
            stretches.push([y, slope * sign, 0.0, 0.0]);
            stretches
        };
        let (up, down) = (side(1.0, up), side(-1.0, down));
        let areas = [&up, &down].map(|side| {
            let widths = points(first, (side.len() - 2) / PARTS);
            let widths = std::iter::once(first).chain(widths.windows(2).map(|two| two[1] - two[0]));
            let mut sum = 0.0;
            let parts = side.iter().zip(widths).map(|([a, b, c, d], wide)| wide * (a + b / 2.0 + c / 3.0 + d / 4.0));
            std::iter::once(0.0)
                .chain(parts)
                .map(|part| {
                    sum += part;
                    sum
                })
                .collect()
        });
        Curve { first, each: 1.0 / first, up, down, areas }
    }

    /// Which stretch a size lies in, counted in `first`, and how far through it, from 0 to 1.
    #[inline(always)]
    fn place(size: f64) -> (usize, f64) {
        const LOW_BITS: u32 = 52 - PARTS.trailing_zeros();
        if size < 1.0 {
            return (0, size);
        }
        // The octave and its part stand in the number's own highest bits; the rest is the way through that part.
        let bits = size.to_bits();
        let stretch = ((bits >> LOW_BITS) - (1023 << PARTS.trailing_zeros())) as usize + 1;
        let through = bits & ((1 << LOW_BITS) - 1);
        (stretch, through as f64 * (1.0 / (1u64 << LOW_BITS) as f64))
    }

    /// Where the last point lies, on the side that has these stretches.
    fn last(&self, stretches: usize) -> f64 {
        self.first * f64::powi(2.0, ((stretches - 2) / PARTS) as i32)
    }

    /// The area under the curve from 0 to `x`, counted as above 0 on both sides.
    fn area(&self, x: f64) -> f64 {
        let (side, areas) = if x < 0.0 { (&self.down, &self.areas[1]) } else { (&self.up, &self.areas[0]) };
        let (stretch, t) = Curve::place(x.abs() * self.each);
        if stretch >= side.len() - 1 {
            let [y, slope, ..] = side[side.len() - 1];
            let past = x.abs() - self.last(side.len());
            return areas[side.len() - 1] + past * (y + 0.5 * slope * past);
        }
        let [a, b, c, d] = side[stretch];
        let wide = if stretch == 0 { 1.0 } else { f64::powi(2.0, ((stretch - 1) / PARTS) as i32) / PARTS as f64 };
        areas[stretch] + self.first * wide * t * (a + t * (b / 2.0 + t * (c / 3.0 + t * d / 4.0)))
    }

    /// The curve's mean on the way from one sound to the next. It rounds off corners that would fold back.
    pub fn mean(&self, from: f64, to: f64) -> f64 {
        if (to - from).abs() < 1e-6 {
            return self.at(0.5 * (from + to));
        }
        (self.area(to) * to.signum() - self.area(from) * from.signum()) / (to - from)
    }

    #[inline(always)]
    pub fn at(&self, x: f64) -> f64 {
        let side = if x < 0.0 { &self.down } else { &self.up };
        let (stretch, t) = Curve::place(x.abs() * self.each);
        if stretch >= side.len() - 1 {
            let [y, slope, ..] = side[side.len() - 1];
            return y + slope * (x.abs() - self.last(side.len()));
        }
        let [a, b, c, d] = side[stretch];
        a + t * (b + t * (c + t * d))
    }
}

/// The whole number next to it, for one far below 2^51. Not every processor has a quick instruction for it.
#[inline(always)]
fn whole(x: f64) -> f64 {
    const BIG: f64 = 1.5 * (1u64 << 52) as f64;
    (x + BIG) - BIG
}

/// A sine that is the same on every machine: within 6e-10.
#[inline(always)]
pub fn sine(x: f64) -> f64 {
    let turns = whole(x * (1.0 / PI));
    let r = x - turns * PI;
    let s = r * r;
    let y = r
        * (1.0
            + s * (-1.0 / 6.0
                + s * (1.0 / 120.0
                    + s * (-1.0 / 5040.0 + s * (1.0 / 362_880.0 + s * (-1.0 / 39_916_800.0 + s / 6_227_020_800.0))))));
    // Every second half turn is upside down.
    y * (1.0 - 2.0 * (turns - 2.0 * whole(turns * 0.5)).abs())
}

/// What bends the sound.
#[derive(Clone, Debug, Default, PartialEq)]
pub enum Shape {
    #[default]
    Straight,
    /// `size * sin(speed * x)`: it folds the sound back, the louder the more often.
    Sine {
        size: f64,
        speed: f64,
    },
    /// Straight above `-center`; below it, it goes on with another slope. A slope below 0 turns the sound round.
    Turn {
        gain: f64,
        center: f64,
        slope: f64,
    },
    /// `size` times a saw of `x * speed`, which jumps from the top to the bottom. It works at twice the rate, as jumps have
    /// many highs, and is three samples late.
    Wrap {
        size: f64,
        speed: f64,
    },
    /// Steps that are wider the louder the sound is, up to `most`, and none at 0: a sound between
    /// `size * (exp(growth * n) - 1)` and the same with `n + 1` becomes the one with `n + 1/2`. It takes a new one only
    /// every `hold` samples, first at the one numbered `turn`.
    Steps {
        size: f64,
        growth: f64,
        most: f64,
        hold: usize,
        turn: usize,
    },
    Bend(Curve),
    /// The mean of a curve between each sample and the last one: half a sample late.
    Mean(Curve),
    /// A transformer's coil, whose current takes away from the sound. Its current goes by its flux, the sum of what is
    /// left: `small` times it, and `big` times its power `power`.
    Coil {
        small: f64,
        big: f64,
        power: f64,
    },
}

/// A shape at work.
#[derive(Clone, Debug)]
pub enum Bender {
    Plain(Shape),
    Steps {
        /// From which size on a sound goes to each step, and where that step lies.
        steps: Vec<[f64; 2]>,
        hold: usize,
        turn: usize,
        last: Both,
    },
    Mean {
        curve: Curve,
        last: Both,
    },
    Wrap {
        size: f64,
        speed: f64,
        /// The last four samples that went in, and then what the last four between two samples became. The newest is first.
        held: [Both; 8],
    },
    Coil {
        /// The flux after a step, by the flux before it with the whole sound added.
        next: Curve,
        rate: f64,
        flux: Both,
    },
}

impl Bender {
    pub fn new(shape: &Shape, rate: f64) -> Bender {
        let (small, big, power) = match *shape {
            Shape::Coil { small, big, power } => (small, big, power),
            Shape::Steps { size, growth, most, hold, turn } => {
                let step = |n: f64| size * (growth * n).exp_m1();
                let steps = (0..).map(f64::from).take_while(|n| *n == 0.0 || step(*n) < most);
                let steps = steps.map(|n| [step(n), step(n + 0.5)]).collect();
                return Bender::Steps { steps, hold: hold.max(1), turn: (hold - turn) % hold.max(1), last: [0.0; 2] };
            }
            Shape::Mean(ref curve) => return Bender::Mean { curve: curve.clone(), last: [0.0; 2] },
            Shape::Wrap { size, speed } => return Bender::Wrap { size, speed, held: [[0.0; 2]; 8] },
            _ => return Bender::Plain(shape.clone()),
        };
        // `flux + current(flux) / rate = sum`, solved for the flux.
        let solved = |sum: f64| {
            let (size, step) = (sum.abs(), 1.0 / rate);
            let (mut low, mut high) = (0.0, size);
            for _ in 0..200 {
                let middle = 0.5 * (low + high);
                let too_much = middle + step * (small * middle + big * middle.powf(power)) > size;
                if too_much { high = middle } else { low = middle }
            }
            let flux = 0.5 * (low + high);
            let slope = 1.0 / (1.0 + step * (small + big * power * flux.powf(power - 1.0)));
            [flux * sum.signum(), slope]
        };
        Bender::Coil { next: Curve::new(1e-6, 20, solved), rate, flux: [0.0; 2] }
    }

    pub fn run(&mut self, sound: &mut [Both]) {
        match self {
            Bender::Plain(shape) => match shape {
                Shape::Straight | Shape::Coil { .. } | Shape::Steps { .. } | Shape::Mean(_) | Shape::Wrap { .. } => {}
                &mut Shape::Sine { size, speed } => each(sound, |x| size * sine(speed * x)),
                &mut Shape::Turn { gain, center, slope } => {
                    each(sound, |x| gain * if x > -center { x } else { slope * (x + center) - center });
                }
                Shape::Bend(curve) => each(sound, |x| curve.at(x)),
            },
            Bender::Steps { steps, hold, turn, last } => {
                for sample in sound {
                    if *turn == 0 {
                        *last = sample.map(|x| {
                            let below = steps.partition_point(|step| step[0] <= x.abs());
                            if x == 0.0 { 0.0 } else { steps[below - 1][1].copysign(x) }
                        });
                    }
                    *turn = (*turn + 1) % *hold;
                    *sample = *last;
                }
            }
            Bender::Mean { curve, last } => {
                for sample in sound {
                    let to = *sample;
                    *sample = [curve.mean(last[0], to[0]), curve.mean(last[1], to[1])];
                    *last = to;
                }
            }
            Bender::Wrap { size, speed, held } => {
                let saw = |x: f64| {
                    let turns = *speed * x;
                    2.0 * *size * (turns - whole(turns))
                };
                // Half way between the middle two of four samples.
                let between = |[a, b, c, d]: [f64; 4]| (9.0 * (b + c) - (a + d)) / 16.0;
                for sample in sound {
                    held.copy_within(0..3, 1);
                    held.copy_within(4..7, 5);
                    held[0] = *sample;
                    for (side, out) in sample.iter_mut().enumerate() {
                        let four = |from: usize| std::array::from_fn(|i| held[from + i][side]);
                        let new = saw(between(four(0)));
                        held[4][side] = new;
                        *out = 0.5 * (saw(held[3][side]) + between([new, held[5][side], held[6][side], held[7][side]]));
                    }
                }
            }
            Bender::Coil { next, rate, flux } => {
                let step = 1.0 / *rate;
                for sample in sound {
                    for (x, flux) in sample.iter_mut().zip(flux.iter_mut()) {
                        let new = next.at(*flux + step * *x);
                        *x = (new - *flux) * *rate;
                        *flux = new;
                    }
                }
            }
        }
    }

    /// All that it remembers.
    pub fn memory(&mut self) -> impl Iterator<Item = &mut f64> {
        match self {
            Bender::Coil { flux, .. } => flux.iter_mut(),
            Bender::Steps { last, .. } | Bender::Mean { last, .. } => last.iter_mut(),
            Bender::Wrap { held, .. } => held.as_flattened_mut().iter_mut(),
            Bender::Plain(_) => Default::default(),
        }
    }
}

#[inline(always)]
fn each(sound: &mut [Both], bend: impl Fn(f64) -> f64) {
    for [left, right] in sound {
        *left = bend(*left);
        *right = bend(*right);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_curve_goes_through_what_it_was_made_from() {
        let curve = Curve::new(0.01, 9, |x| [(3.0 * x).tanh(), 3.0 / (3.0 * x).cosh().powi(2)]);
        for i in -4000..4000 {
            let x = f64::from(i) * 0.001;
            assert!((curve.at(x) - (3.0 * x).tanh()).abs() < 2e-4, "{x}: {}", curve.at(x));
        }
    }

    #[test]
    fn a_curve_goes_on_straight_past_its_end() {
        let curve = Curve::new(0.5, 2, |x| [2.0 * x + 1.0, 2.0]);
        for x in [-1000.0, -2.0, -0.3, 0.0, 0.3, 1.9, 2.0, 77.0] {
            assert!((curve.at(x) - (2.0 * x + 1.0)).abs() < 1e-9, "{x}: {}", curve.at(x));
        }
    }

    #[test]
    fn the_sine_is_one() {
        for i in -20_000..20_000 {
            let x = f64::from(i) * 0.0137;
            assert!((sine(x) - x.sin()).abs() < 7e-10, "{x}");
        }
    }

    #[test]
    fn steps_grow_with_the_sound() {
        let mut sound = [0.004, 0.02, -0.03, 0.0, 0.5, 5.0].map(|x| [x; 2]);
        let steps = |hold| Bender::new(&Shape::Steps { size: 0.1, growth: 0.1, most: 1.0, hold, turn: 0 }, 176_400.0);
        let mut held = sound;
        steps(1).run(&mut sound);
        let step = |n: f64| 0.1 * (0.1 * n).exp_m1();
        for (made, want) in sound.iter().zip([step(0.5), step(1.5), -step(2.5), 0.0, step(17.5), step(23.5)]) {
            assert!((made[0] - want).abs() < 1e-12, "{} {want}", made[0]);
        }
        steps(4).run(&mut held);
        assert_eq!(held, [sound[0], sound[0], sound[0], sound[0], sound[4], sound[4]]);
    }

    #[test]
    fn a_wrap_jumps_and_keeps_quiet_sounds() {
        let wrapped = |level: f64| {
            let mut sound: Vec<Both> = (0..2000).map(|i| [level * (0.01 * f64::from(i)).sin(); 2]).collect();
            Bender::new(&Shape::Wrap { size: 0.5, speed: 1.0 }, 176_400.0).run(&mut sound);
            sound
        };
        for (i, made) in wrapped(0.4).iter().enumerate().skip(10) {
            assert!((made[0] - 0.4 * (0.01 * (i as f64 - 3.0)).sin()).abs() < 1e-6);
        }
        let loud = wrapped(0.7);
        assert!((loud[160][0] - (0.7 * 1.57f64.sin() - 1.0)).abs() < 1e-6, "{}", loud[160][0]);
    }

    #[test]
    fn the_mean_of_a_curve_is_that_of_its_values() {
        let curve = Curve::new(0.01, 6, |x| [(3.0 * x).tanh() + 0.1 * x * x, 3.0 / (3.0 * x).cosh().powi(2) + 0.2 * x]);
        for (from, to) in [(-0.3, 0.5), (0.004, 0.3), (0.2, 0.1), (-0.9, -0.05), (0.3, 2.0), (0.1, 0.1 + 1e-7)] {
            let parts = 20_000;
            let along = |i: i32| from + (to - from) * (f64::from(i) + 0.5) / f64::from(parts);
            let want = (0..parts).map(|i| curve.at(along(i))).sum::<f64>() / f64::from(parts);
            assert!((curve.mean(from, to) - want).abs() < 1e-7, "{from} {to}: {} {want}", curve.mean(from, to));
        }
    }

    #[test]
    fn a_coil_lets_highs_by_and_bends_lows() {
        let coil = Shape::Coil { small: 12.0, big: 1e4, power: 1.7 };
        let peak = |hz: f64| {
            let mut sound: Vec<Both> =
                (0..176_400).map(|i| [2.0 * (2.0 * PI * hz * f64::from(i) / 176_400.0).sin(); 2]).collect();
            Bender::new(&coil, 176_400.0).run(&mut sound);
            let half = &sound[88_200..];
            let squares: f64 = half.iter().map(|v| v[0] * v[0]).sum();
            (squares / half.len() as f64).sqrt()
        };
        assert!((peak(2000.0) - 2f64.sqrt()).abs() < 0.01, "{}", peak(2000.0));
        assert!(peak(30.0) < 1.0, "{}", peak(30.0));
    }
}

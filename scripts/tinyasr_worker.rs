// SPDX-License-Identifier: GPL-3.0-or-later
// Standalone offline worker. Input is mono 16 kHz little-endian f32 PCM.
// Each output line contains start, end and one UTF-8 word, delimited by tabs.
use std::io::{self, Read, Write};
use tinyasr::{Models, Transcription, DEFAULT_BEAM, SAMPLE_RATE};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let model_dir = std::env::current_exe()?.parent().ok_or("no model dir")?.to_owned();
    let models = Models::load_file(
        model_dir.join("en-ru-uk.tzf"),
        model_dir.join("silero_vad.onnx"),
    )?;
    let mut transcription = Transcription::new(&models, "ru", DEFAULT_BEAM)?;
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    let mut data = vec![0_u8; 4 * SAMPLE_RATE as usize];
    loop {
        let mut used = 0;
        while used < data.len() {
            let n = input.read(&mut data[used..])?;
            if n == 0 {
                break;
            }
            used += n;
        }
        if used % 4 != 0 {
            return Err("truncated PCM".into());
        }
        let samples: Vec<f32> = data[..used].chunks_exact(4).map(|v| {
            let sample = f32::from_le_bytes([v[0], v[1], v[2], v[3]]);
            if sample.is_finite() { sample.clamp(-1.0, 1.0) } else { 0.0 }
        }).collect();
        transcription.push(&samples);
        if used < data.len() {
            transcription.finish();
        }
        for word in transcription.by_ref().flatten() {
            let text = word.text.replace(['\r', '\n', '\t'], " ");
            writeln!(output, "{:.3}\t{:.3}\t{}", word.start, word.end, text)?;
        }
        if used < data.len() {
            return Ok(());
        }
    }
}

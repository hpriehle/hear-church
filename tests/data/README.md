# Test recordings

`ami-es2008a-array2-far.flac`: one minute (3:30 to 4:30) of meeting ES2008a from the AMI Meeting Corpus, far-field
microphone Array2-01, as recorded (mono, 16 kHz, no gain or filtering; only cut and stored as FLAC).

Source: https://groups.inf.ed.ac.uk/ami/corpus/
(`amicorpus/ES2008a/audio/ES2008a.Array2-01.wav` on the corpus mirror).

The AMI Meeting Corpus is by the AMI Consortium and is licensed under Creative Commons Attribution 4.0
International (CC BY 4.0, https://creativecommons.org/licenses/by/4.0/).

To make it again: `ffmpeg -ss 210 -t 60 -i ES2008a.Array2-01.wav -c:a flac ami-es2008a-array2-far.flac`

#!/bin/bash
# at most 100 minutes
# Train LFM3-1.7B, run 1 of the night: the settings of Gemini's run, and other examples. 2,600 are Gemini's, 1,800 were
# written one by one, 3,600 are made by night/make_data.py. All are invented. Through .metal_bridge/queue (night/train.sh).
# First it makes a key pair in /tmp for the next script, which scores the models on an encrypted set: the private key
# never leaves this Mac, and only the public one is printed.
set -u
KEY=/tmp/zpkt-night-key.pem
[ -f $KEY ] || (umask 077; openssl genrsa -out $KEY 2048 2>/dev/null)
openssl rsa -in $KEY -pubout 2>/dev/null
bash "$(dirname "$0")/train.sh" 1 1000 3e-4 16 2600 1800 3600

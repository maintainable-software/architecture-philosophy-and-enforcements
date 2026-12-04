{ runCommand, makeWrapper, python3, schema }:
runCommand "homelab-counter-v${toString schema}" {
  nativeBuildInputs = [ makeWrapper ];
  meta.mainProgram = "counter";
} ''
  install -Dm444 ${./counter.py} "$out/lib/counter/counter.py"
  install -Dm444 ${./store.py} "$out/lib/counter/store.py"
  install -Dm444 ${./index.html} "$out/lib/counter/index.html"
  makeWrapper ${python3}/bin/python3 "$out/bin/counter" \
    --add-flags "-B $out/lib/counter/counter.py" \
    --set COUNTER_SCHEMA ${toString schema} \
    --set COUNTER_REVISION "$out"
''

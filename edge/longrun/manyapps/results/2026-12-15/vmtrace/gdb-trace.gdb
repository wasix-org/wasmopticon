set pagination off
set confirm off
set print thread-events off
set logging overwrite on
set logging file /tmp/edge-owner-results/vmtrace/gdb-ptr.log
set logging enabled on
set $new = 0
set $dropped = 0
set $instantiated = 0
break _RNvMs1_NtCs6peaXNJHS2Y_9wasmer_vm8instanceNtB5_10VMInstance3new
commands
silent
set $new = $new + 1
printf "VM_NEW count=%d return_slot=%p\n", $new, $rdi
continue
end
break _RNvXs0_NtCs6peaXNJHS2Y_9wasmer_vm8instanceNtB5_10VMInstanceNtNtNtCs8uuN1nrGffB_4core3ops4drop4Drop4drop
commands
silent
set $dropped = $dropped + 1
printf "VM_DROP count=%d self=%p\n", $dropped, $rdi
continue
end
break _RNvMs7_NtNtCsgY8aWUNzs6w_15wasmer_compiler6engine8artifactNtB5_8Artifact11instantiate
commands
silent
set $instantiated = $instantiated + 1
printf "ART_INSTANTIATE count=%d artifact_self=%p\n", $instantiated, $rsi
continue
end
continue

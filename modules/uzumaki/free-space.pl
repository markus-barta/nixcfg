#!/usr/bin/perl
# OPS-284, see free-space.nix. launchd starts this once per connection, with the connection as
# standard input, output and error. The answer: "Data<TAB>free bytes<TAB>total bytes", then "ok".
# Arguments: the volume, and the address of the only one who gets an answer.
use strict;
use warnings;
use Socket qw(inet_ntoa sockaddr_in);

open(STDERR, ">", "/dev/null") or exit 0;
my ($volume, $asker) = @ARGV;
my (undef, $peer) = sockaddr_in(getpeername(STDIN) // exit 0);
exit 0 unless inet_ntoa($peer) eq $asker;

alarm 10;
open(my $df, "-|", "/bin/df", "-P", "-k", $volume) or exit 0;
my @lines = <$df>;
close($df) or exit 0;
# Filesystem, blocks, used, available, capacity, mounted on. A volume that is not mounted answers
# with the numbers of the one below it.
my (undef, $total, undef, $free, undef, $mounted) = split(" ", $lines[-1], 6);
chomp($mounted);
exit 0 unless $mounted eq $volume && $total =~ /^\d+$/ && $free =~ /^\d+$/;
printf "Data\t%d\t%d\nok\n", $free * 1024, $total * 1024;

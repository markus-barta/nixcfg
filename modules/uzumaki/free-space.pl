#!/usr/bin/perl
# OPS-284, see free-space.nix. launchd starts this once per connection, with the connection as
# standard input and output. The answer: "Data<TAB>free bytes<TAB>total bytes", then "ok".
# Arguments: the volume, and the only network that gets an answer (address and prefix length).
use strict;
use warnings;
use Socket qw(inet_aton sockaddr_in);

my ($volume, $network, $length) = @ARGV;
my $number = sub { unpack("N", shift) };
my $mask = (0xffffffff << (32 - $length)) & 0xffffffff;
my (undef, $peer) = sockaddr_in(getpeername(STDIN) // exit 0);
exit 0 if ($number->($peer) & $mask) != ($number->(inet_aton($network)) & $mask);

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

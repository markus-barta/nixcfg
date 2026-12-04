# OPS-841 — post-quantum hybrid-only agenix secrets (ML-KEM-768 + X25519, age >= 1.3).
#
# Files here are wrapped only to age1pq1 recipients: each host's own identity
# from modules/shared/pq-age-identity.nix (/etc/age/pq-recipient.txt on the
# host) plus the recovery host csb1. age refuses to mix hybrid and classic
# recipients in one file, so these entries live outside secrets.nix and
# `agenix --rekey` (classic SSH identities) never tries them. Re-wrap on a host
# that can decrypt the file (age -d -i /run/age-pq/identity.txt | age -r …),
# never through an editor. tests/T47 checks the stanza types and counts; before
# committing a new or re-wrapped file, decrypt it on the consumer host and on
# csb1 and compare hashes (T47 cannot prove the stanza contents; see T47 header).
let
  pq = {
    hsb1 = "age1pq1nhj2dplr0ugwftzp5vxp8g5vltmucrnuhsn5wgs90vvqw23wqymjesa89aukyf472f0xkqef7yxp4uhqrgagww9mc2kcpsg7tgyy8ej639gpvwy5esa94322n4nyyx8j8v9pyg3w77fhfe2r9a5x4qfm86tt8yn2s64gf5aqnc5ucs64pktrzn9qwy4we7jhsgnna2vxepaa3wvvca0x42s56ps8v504hw87crfcymqenqnm9kyfql09jzrpnpd0qs3raqygqzdrj5eqc63djtvkzz3gj7unxtuhah3fq2q2sttdgxruldjt6mp8vvp8snsvjg9e4fmgyzu8n07ghler2ak22hnq2q8lw5d3kqn2apc506fld3y6wajaf4ecqf9xun8u5rfp5kn7xx2vhx5pzxdtyfgvr3p5hrsu8np2x3a3ys26k54hj77uq04zwq573f2e48zfz5krxs92w8rd0fjqguprtu35eptvpa3pn2qkgs2squflrn3kr4apq7e78vse8ysmtge7nsvetuazy6dqyje8szc05jd24ags86jke8x78g3d8zcvz99rusgc7p2n4q664fgmuk8csfqxkjwypu5ut85cqd072qqv4sd78t6q4n33z5s9xf909f0m0y5j96r3htcxw78c43qp6gjvry2k3ktjpe6cqt90qmqqjkp8a74cgkqzkaeyz86lx9skrvptvfkvznaud5qrwpz9tj65lw9qaf2dnmfxut395k7fsfuf5gg06gqvm39r8ldvezgucxswwjaw27dmdng4eds9nm4tqppgg2jzxgz4vxs2ygwre94lvtx65frwwdrhl0fvfvpqdsafk2mgk96vrkynxlmpgq9fjv3dgsq37dsujyswcc2jvu79dc683nm6dz4qccewth26srhft44zczxf6eprhj25pssvsfmmtevrzwuw5dlrus4gjt94j5tnzwydkg50d2gdhs47a0d9x57twqzhszegvjj8yv3u4ccme6d64qwhtt575hq2zwy9y36qnd9g27r3fnmn02588pd47yd2a8cxwj7fh3husegx2svddnc2gk7552puj93jw5752cd5guzte3a6v6ckyq546ecws6xz7q65e7nu8d6d5us8yafu7jqhw5aneqghy6rqcf0vhv5je4s5l0s4nutq87wqnsl3q3958uy2wj4qemfk8jy8xkkmxjx40uc2z82f2scz5pykj0pgz3klygafysxzys92spjzs5st3dnqew2mpteks5664m38htygndzzmgqcd67tmgp6r2rwnxyxz46h4aevahe8r6xe3jlx22n2eghaz2u7vh34k59ppjerqy2nwf606vfu6m6m0em5ftjr5rjr4jngh4wxlvqzdxxx20qz0dh75e6rvgtzwsp6sjartylx25up32uqgdxpyatu782ve5lmnv5jaym9ucc932g3vjvnxgu82wm7wshntw4p0vvzhh3vv7gas7v5z9kzzak0kdkqnnv5euptvm2wjtxj8gs96572k7pudxt9ttq07swl372fwymc0ghm8ax5yp5ywavw749nkypcwejkwpy7hjmt7u0uup4mnmvj8nvsqvty2rhqgmy4waptq4gpaunmnq9lky6auezgdaa6ltjyff7k5cultnvzf36ye2ytzrwqy9qs3havz0fxcpwy5rzcg84fm49fje36eshj6ap0ac569zwyhyq5elpc8fzjadqglgtxhnde7tk6z8dvwf4u794qg4upgue4vza504z9fwhs7g5xcar5hqcxaemqkxu8gztvywfvlc96xmzvf7f5dmyeyk6uuz0s3pak3w3czga0f4j5m0mwy9rdreku94yxmwp856dzz0eu0ha5c4hs9uqpz64r2uzavv7dtu59u6wq285smgmxcelrtn9a4dy6ngx3xc928ddd";
    csb1 = "age1pq1rd4zu3tcgjgwwfppszct6xdaxt2tu95gzxv50j03gqta3dmn3kepktnmyh3f4ffptpt5gxetzk3r0ah8chpuwmdpzgashlqvmhp2u83p8g0tq8lg3vzwktpscm9svsj69dk9e82auecz755npv6jdltjeva6sl68638spzm7h0repz6cf7fwhgm4kgat4ue95frgcu4pknt85rvcj9fzu2cm5zykhh3vvla5ns65hy6upw6eqrrse7p32wzs59lt0dnku6gvqcygnkyy4d64cgqm4xa6xa2hg3p4rnff852lny2sqrpvgkwwcxtkjljm5cy2zfxp5czdpvp7yhvuq7g3tyr4x7e96yt37x5fl6qk66yux8q5wunrkzxdnguldtesdz4krrj6j0pj6e5jsja4vue38grjx956khsk5espv34l8sphyanrdy65nqvlk6gruuyxqa9s3djczd7pwqz4vfee9cdcnm2yjdqm3g3xw9s74fphduat6c9mjl060stckn656anw25td7fyg4tukrl0x3fhslfvyqztltqxtu2ushyfkhv8690zd9e9dl5xgahksvw0vwsx6cf3e6nrthwyc9n0n0xq8xcj9sqgjcarqsjvzwxehheejscn0ypdxv0zpl044l5hudrzjzl4hfg35xfpjgcvgh4vzt59g3prnm2wjxzswws38mg9etxlp2gy95f36m35m96m8a3qv2qjyw3txvg9zv2gwdyy9p06et3q0gdveskw6xpcs37w98glyr9m0k42qly77j7feqtgg8l6ejcxnkqy6z663xa9h62ctqhmu8uz85f4v6ydeajucnffq274ygwkvwphh2p8j3z3mpadj0fx4jrqlc8jlfxpupvyf2vazpx76e0ty4fy67u0nmcdrprznxns8pqjrrx32jlxdmlpz7tqvnudkh8turye9kjv87gnu5y9382dvexstgty2ut8na93q3cue0d2sx9903gk7xyf9dqgfm2484hhqezl9dnlfw4fv9unwdrqrw03qq5sc57lrjvaet4szrkjelp7cj7hf994naz3tj44w0zyjapf6rvp8rtyln3e9s23vm0mv9jechmnmj67a9w6h9fqzkvccn9dxflakdfpt7k5qj2gkepgkj6qg4gfmrjklwdh5vv9hmtxycytt466k3zvxsxxkwcs7gcpzy6d4xa8cz6x70wy3wcz4ndp9zjfrx6kwk0d8gs3sypae5jp8n7vnp7y85y3muw6xuk2p39cv3fty9vd95ej7cjcg6ucc06qmedtns9rg0yssenxrhkdzzpmxd6ktsa385dhdy7gfuvru32je8w52je29tzwjnfng5ftyrtk9xt7pryuhtykx67k0xlpkfgn8cgqnjkknk3dgzlqq9qmydw2q0t5tvhh8563huys28kqs9rfmwyd8w3jatdr6x6p2fse5au5f06ffsldk5349yycu8pne68grppwr49e6zsyekswuw7cugs6xmw4zxf5l3pls5pxln25z6fzqwtg4npvjq7gxvkce7zg2z3yyxpy55md28za7645descqnpmpxvskg6tjhyn9htz8qp40aw3pj05tzp7u53vndsnkn8rs8xqf3enrnumhx4eh2fsua6zwsf5tetapgg94ythux0r4jcv8qq6fqxymxt9mk4skmsg9vu6rdvc2d6jfjpqnfvcygx6pfskvtecucn44yn9ltsrtajcv2c52wjff60vgh60dgr8xqushkgrklfy69e7h84kxtsdhyhzlk9zpaygy0qeqykc8rvced34tt7w00g2sg64jvh0zynn7crrfgsk5mcwekhnztcw27fhr3f8jmwfyayta4kncg2aye7kf57cttmtaaxmaqk709ymnhszkmw7w64w74465mj9mrqkuu2kwqalf7sq6ysmxe2gx"; # recovery host
  };
in
{
  # Throwaway canary of the pilot: random, unused by any service.
  "hsb1-pqc-canary.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-tailnet-watch-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-zufahrt-gw-token-sha256.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-opusweb-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-ir-bridge-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "fritzbox-smb-credentials.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-fritz-tripwire-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-funkeykid-api-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-mailrelay-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-mosquitto-conf.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-mosquitto-passwd.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-mqtt-client-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-pixdcon-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-recovery-password.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-restic-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-restic-ssh-key.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-smarthome-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-tapo-c210-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-tm-smb-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-turbogmailify-config.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "hsb1-zigbee2mqtt-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "opus-stream-hsb1.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
  "pharos-beacon-hsb1-env.age".publicKeys = [
    pq.hsb1
    pq.csb1
  ];
}

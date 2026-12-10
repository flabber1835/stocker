"""One complete URL-selected trading source edge, with no financial authority."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Mapping

from sentinel import structural_refactor_source_basis as structural

BASE_REVISION = 'e790d2120d3e0d69b0c7a8935ab2de8d9d2c4666'
BASE_SOURCE_SHA256 = '6d83f60c1503637cf0f6f8b6757d41ca47d5e1afa768da99c01a82d98b4c62db'
RETAINED_REVISION = '403617ec3df4ba0950a989fa140038802f7e7b6e'
RETAINED_SOURCE_SHA256 = 'd83a9932ae32e0d87adde8691fcc36a7a8c1d93658f2c0ce954a211363918691'
PREVIOUS_BASE_REVISION = '71b7c2a113dca8882f4cbf7a03d79f771e383092'
REVIEWED_PREDECESSOR_REVISION = 'bdb975c88c90a80c1ee7c98aed6dceeee12c8fc5'
DASHBOARD_PREDECESSOR_REVISION = 'f58c22fba3d3f88d410084d051ca86b7d99562df'
INSTALLED_PREDECESSOR_REVISION = '2e5e856c34e50958810a51f89e32b20db6a776a2'
PAPER_RELEASE_PREDECESSOR_REVISION = 'fcfbd7b1e8bd1134ad14563347ab9df0980c545f'
VERIFIER_PREDECESSOR_REVISION = 'b0d516022b1cc20375d987e7cf94236ce061710f'
OPERATIONAL_PREDECESSOR_REVISION = '4122aa29bc86dcf5c4e5d6a91047030a95bf9890'
PATCH_PREDECESSOR_REVISION = '35e3a118a8ee4d4efea5857f6e96d4dd8e23724a'
LOCAL_PROBE_PREDECESSOR_REVISION = '4a395bfb4f13ba0f34fa0121fa62991fe7b38fed'
PREPARATION_PREDECESSOR_REVISION = '4a08f5961a2dd0d5b174509b6afa4aa7d61d88a3'
CHECKPOINT_ACCESS_PREDECESSOR_REVISION = '67458b20746979d08b8091f4519122bca528174f'
FEED_DISPLAY_PREDECESSOR_REVISION = 'e97a15753a71cb7e4e033db6171f1a2ee0e15955'
STARTUP_PREDECESSOR_REVISION = '64da9cccb49040acc4f32434bcdf6c31b7b6259e'
EFFICIENCY_PREDECESSOR_REVISION = 'c0d4ed7b6888e63c9d49584c6fcf063c6950f8f9'
DIAGNOSTIC_PREDECESSOR_REVISION = '8fafcfae9c46f471a834d7bd221497d6d940732a'
ROOT_CAUSE_PREDECESSOR_REVISION = 'ba05fe76950fe6d976e08edaadfd88a9e39dec0e'
READ_COST_PREDECESSOR_REVISION = '29ff5f6592a46e89f13ed5d8416503071dc74ccf'
LIVENESS_PREDECESSOR_REVISION = 'c2569a4cb5085db15e24222478a1d5c98c53c74f'
IDENTITY_AVAILABILITY_PREDECESSOR_REVISION = '34a28504a87610fd5c159115fc0b75017ae944ea'
WORK_COORDINATION_PREDECESSOR_REVISION = '4bca82da1daff430b4f087493e4f200d2e9719dd'
PANEL_PRESENTATION_PREDECESSOR_REVISION = 'a0a82c6ad9211fdcf9fdad9faa801b8af65239ea'
STARTUP_PROFILE_PREDECESSOR_REVISION = '430462d951653469157b5746830c0002f10f41fe'
ACTIVATION_HEALTH_PREDECESSOR_REVISION = '2714afbb25fd169295358e035cefff59db2bf67d'
PLAN_WORK_PREDECESSOR_REVISION = '1e7f4b181fbcb998b3086833ab813c21b1c2ca8e'
BACKUP_RENEWAL_PREDECESSOR_REVISION = '5ea4452570ebf526714fe64320001fb275418f1a'
OPENING_OBSERVATION_PREDECESSOR_REVISION = '2059a359616a719e816003a48ec925868eec90e1'
BOUNDARY_DISPLAY_PREDECESSOR_REVISION = '953351dc005b49db768d8462f727f92ffb77b58f'
DISPLAY_DEPENDENCY_PREDECESSOR_REVISION = '7d267e004b894b4d98ccad977bbbc041dcf4b11c'
DISPLAY_SEQUENCE_PREDECESSOR_REVISION = '4c13138360be48ca67255cea3b363b7b9abdb7a4'
CLOSE_TRACE_PREDECESSOR_REVISION = '69c4d175356c1b4fffa680a39f886fa29f9053e1'
ACCOUNT_CLOCK_PREDECESSOR_REVISION = '4c90f4eebb660ee31947739d149a461f7576bcb9'
INTEGRITY_WORK_PREDECESSOR_REVISION = '277160861e2353d8ad93d15da8e2615ebdb11c18'
BACKUP_DEADLINE_PREDECESSOR_REVISION = '4dd0a32473caf25faac0a6e57491aaa5bed56ef2'
MAINTENANCE_CONTINUITY_PREDECESSOR_REVISION = '9484f7ec9612148f0496320db01a838696979719'
OPENING_REPAIR_PREDECESSOR_REVISION = 'e4d8671cb84af325fb5000cf8eaa2a4e0cf454c7'
TRANSPORT_RESOLUTION_PREDECESSOR_REVISION = '1842da067bd5f23bf8fc9ca88859e8208d8b302e'
RETIREMENT_RENEWAL_PREDECESSOR_REVISION = '9d0743834b63a6705b3638a291a8b32f390a9eca'
INSTALL_CRITICAL_PATH_PREDECESSOR_REVISION = '21dfb0e8508d8d924a8b29a121977b1502997a0c'
CLOSE_ROOT_PREDECESSOR_REVISION = '42d775b6952138191f89deb5054f97c079624bc2'
BACKUP_REFRESH_PREDECESSOR_REVISION = '3f7a8eb072cdc661a2800d1a9bf409b687a34f32'
BACKUP_MARGIN_PREDECESSOR_REVISION = '047b3910cbb107fd303d214b4945069bdc688948'
OPENING_STABILITY_PREDECESSOR_REVISION = '75b7c14f32f2e710561ef86a2d3d0782a019b355'
MARKET_BUY_PREDECESSOR_REVISION = '5a49fa1b0e658bbb59dccda4089bb3ec1aada0e3'
CLOSE_RELIABILITY_PREDECESSOR_REVISION = '1692c0421084198e3cba03d098d2d0f92adbb79d'
SIMPLIFICATION_PREDECESSOR_REVISION = 'd75e75a01051662e8948254ebbd562a15c8fac3e'
BACKUP_HEADROOM_PREDECESSOR_REVISION = 'a81a9e406997e4057f92c2be4b33ba89a060e038'
OPENING_RECOVERY_PREDECESSOR_REVISION = 'fad555c0ea0449a9225b01c8f6d96e22140b35b3'
CASH_CORRECTION_PREDECESSOR_REVISION = '509b66c5f50ffbe4b22331a471c1d021c9dde99d'
OPEN_CLOSE_DASHBOARD_PREDECESSOR_REVISION = '35761cbbb2232c0fcb51cd37c97cdf5c3851ca17'
ROLLING_GO_INDEX_PREDECESSOR_REVISION = '5ebacfb46d8fbc15e3b698b11bb610d951565d92'
NATIVE_FEE_POSTING_DELAY_PREDECESSOR_REVISION = 'e9ef8b51259898a84f4b2c21f8e601e9ed9a5922'
OPENING_OUTCOMES_PREDECESSOR_REVISION = 'aed1a26c335281169c6d8067b1ce2e7de1632053'
ZERO_SHARE_RETRY_PREDECESSOR_REVISION = '0ca281a0f7f8f03a02407b297e3d0383461bc1d3'
NOV13_CLOSE_PREDECESSOR_REVISION = 'e8a51971a9e7479bdd6c9c5c66326f2397d9bab9'
FRACTIONAL_PREDECESSOR_REVISION = 'aed1a26c335281169c6d8067b1ce2e7de1632053'
NOV13_INSTALLED_REVISION = 'e6e1274d879103e9282c3ad2d7427560ca3b7290'
ORDER_AMOUNT_INSTALL_PREDECESSOR = '35142ac00b36f4d4c50c1ca4a03aa1e67f1a8b50'
FRACTIONAL_INSTALLED_REVISION = '516c44e53d90469fd5f13d71ff21a1a23497376e'
FRACTIONAL_LOCAL_PREDECESSOR = '86c304b7ea47e798f9be09d682386a4d31274770'
FRACTIONAL_SETTLEMENT_PREDECESSOR = 'cf2719c9c34870301256f67f26337183e9cb4998'
FRACTIONAL_RECOVERY_PREDECESSOR = '0af88e777cb00a4b6906f6952ae528153d6a8722'
ALPACA_EVIDENCE_PREDECESSOR_REVISION = '61d7b1776949ac86fa89dd49308e27a0dc870ad2'

CASH_SCHEDULER_PREDECESSOR_REVISION = '846f7b85b36ced98f5cf93c61ac91c07615fa7e0'

CASH_PROOF_STORAGE_PREDECESSOR_REVISION = '0bb71e2dc6173fde2b24893d45794373c3570220'

OMITTED_FEE_PREDECESSOR_REVISION = 'c4f815c2ca0d4f11412b41cc84082412a323ecd6'

RETAINED_PREDECESSORS = {
    'd3e282659e3b2b9f122fd5ac07558d0c72dfdb47': (568, 'd26edc336499a26f35927eba65ae78c35cfd637ef51fa8f4e524ac8197111598'),
    'd000423f88e4073d62cd8ce1428f45a26e7a9d00': (568, '2c7459a6a4302c8ae7dea09b7f91650010e67c15c0dc0121edc685d7edab62c4'),
    'ebd093acc35facbe2e71e3c48c4cb28ce742acfb': (568, '0dae9ae51fc2c855be8ca5c586175f685ecdd4739deabf8f5d3e0aa62bd7ca1e'),
    'bee4eb537d1d6e8ed6706071000e0d5f74b5093e': (568, 'fef8662bb59be83c49c9f347064d4d2200cd8af580a78b582278ea85b227ddf0'),
    '1f50dcad70660b3a6d56c9adb4e11c989620b9be': (568, '9ab4005c5ae81907b5690ceea6dcd9e47bb5aa82d257dc02425ad37ff4f79a61'),
    'c422c0ecc9937f6354b3f91ce26212d4d325b872': (568, 'b284c9544d83f9784c059c9e01dd27714786f40b6eb806b85182ffd72388f3bb'),
    '3c50031d6800c407974786c1740147ce9d055314': (567, '4a553af7ff50744669278587079a448505e8ed98943a4802d4c92b1b5fda604f'),
    '846b02d3753d6cb540768ce7fbced4a403d20f59': (567, '3874788b14c80c0781c4c0ce0fe53c3506e724d23380b883862d4967da7975c7'),
    '2b84a50b9aa6106dcfe69f71031fde9b6893fb76': (565, 'ba5111c1009024954a4542e52ff0642049863a429781ef6176549769a168e223'),
    '5b4aebb5c685f916c5f86a2f123eb63d7e1cf443': (565, '06ac5a2be2192c99ab9bbd9d5a6db21c5e0cf9f6a43befbb7e8d549d81d9cf21'),
    'da48cae395dd908fc4f2fed2a28e8187678199da': (561, '8c020b2132eb4952652b9b30793ffa8e4f244d9c364647fc91f259ece21d92bb'),
    '851a0d933b722de2ecbfcc37009c86c11fb7d572': (565, 'e11c56a742c0b08fce11ffccee574b12d281239d4f09dd210fc428a96a62c48d'),
    '0330ee73fc2b9f5988f0b5f7e22f4893999b502e': (564, 'febc549a82bfd6d397b6471578b815c00141baa61e122f68b668faaa5564c3c0'),
    '9400d5bd76a1fea7c99b4bbb833076474da0c06f': (564, '407ab61136d5ed56f3b9dd5b70de7376bf733fb603550b4ed1eab6e640d93bfa'),
    'ac7e8e121b9d0045c04bed7e4b19948234b9f361': (563, 'e9b68a792172b8b0c1b2755b24d5549c34c484cd5ac7ec514310616b99ea1864'),
    '620d11d41331a7d794a02404ef21439d6fc716fc': (563, '0f22f6f20f7e2b46d99e733131d95e13e36dbf572853a34ff72b72034b95198d'),
    'c2eb832189b8a6511a5c64a181d0cb24d6bb65dc': (562, 'b17bcf1c31480f18db5f95d2c63c3779d34b66d841d0d677fad4a63e662d7031'),
    '6f433060c007b15157253e1121b619503850ebb0': (562, '4e97c65ae8b29c1beaffb074f823e0bc484281cbc3880b3200279e0aca6f53d6'),
    'e26c6144d5752773aecb3a8e2d98198269c70f0a': (562, '11a7ffe01c18fc065f2dc37355b78ccf5d4c8ba7e6ad57bf63c7d9d1c0467d0d'),
    'c1bb595c72fa9ea8f406e3b19b7bebedd614c939': (562, '7c52f65c806aaac11e5085c54cb8bb7932d88235cf4e78bae9a875c40e22cc0a'),
    'b371758c78ccb4df8f8fc49e9a6eca09ff5de9a5': (561, '2a5fc9c7c9193da5a02c7b29e5f2143be515ca19e01e41df2393c316e68dbae8'),
    '1d08c1b73b5c0ea5834f928281432127cb9c8054': (561, 'b1842764a687aa2b19854bbb2e1e0e8c731270b5792a20a3a95c63e839e08deb'),
    '895f772a6b9addbeeda98d34265544f768ea2776': (561, 'b8d61f5d84596a3fa186193b40e9dc83534a13d41746c5bd805db0648fcd2e74'),
    '1b4f2a60a132cbe46063807ecf39b0a12e939e07': (561, 'ae86ac8b9ac6e33d4032cb2397bf710f8253e338ecfb81be31aa173c83944533'),
    'ef0892d130c0d5018be62ca1cf8fab6eefebce13': (561, 'c8f78eacc7cdeb1204bed26c7f0133a819a1829d2863698dab3114f58c85df62'),
    '95ff5d48b24d95f8b5eea6c21132f1fc102d5f9a': (561, '04856e303ec1269a093ec95110604e8d14302b0e68d48bdc5c07574792875d90'),
    '0d951b7559af1d3a7bdaa26803fca85a2a21fa2b': (560, 'f8dcbf8d7040a96e261a1dd38432767b3f3ab323529f53dcdc4959b8819e323d'),
    '2170f1b163c3d36b1131176aae14a3eb492c8373': (560, 'a8edda367b370c39ebc68fcdbec00cf2aa1e786ef82b8e926f4c99e561a1dfbe'),
    'f9bd5a6ecda40d45465de8837578ee0c08c6295c': (560, '0c798e5112cb2a7e3651145ed9543f96f5f7507f28eb9ddd370cb4c9ed6ca5ac'),
    '2b8fd0a38bd196651d77aacbd125f10430e2856f': (560, 'c585abe244b694ac96122d4da071e66be985c763c298edd0213cc6b2c345152b'),
    '003353368f2bd5b7f4ec7795cb7e2e149bf70682': (560, '123744a14ce91d327b42189a8e4bec5409e66fd61dcc7f884d5bfc6b3c4501f4'),
    '07bdda588ad9ddd4b50cfa807b11815cd0773aec': (560, '4617902bf57a4ae4b2b6f83d037185c75c327afa8e49983e16cdec7c9cd93bd8'),
    '58fec3ac11c6b9d5e25359f2e65743b425b21b69': (560, 'e22e68517d129199178bcd85847a33390271ed2da3040f3c2ea5b99a400cc41d'),
    'a2f4ce257ff43e3809b1c82b7e13ddefd98818e4': (560, '88bcf0fb4b3e98f952b98f8648120a79409f18877163a22869cba884296c2eb8'),
    'f76f2e0941f98e6bcdb1d236c0f31c894e13d0e8': (560, '6dd500095eba7f15e6ccd10976bc28e15f87716921c191bc6353068376d55c3b'),
    '75d2466cd72a5df8e467ba937d63033c12478b48': (560, 'e2da9b46c04cd306ac457344c1e05758498f3abefb1ec6d24cd053d79bb6150d'),
    'b16640b5721604a1665cc715fadb38349c1dceef': (560, '7ca16a885fb144359668fd13e98f25be7a83c0d8e5212c2c711f3b278fa7d308'),
    'b6013a536f841c778264d4cf471ad2121ed27c53': (560, 'b85582ba36d5603fd6742d120eeb36efb3245bfb6347f82c1af54773850fc814'),
    'ca62f807bcf50881a8953d41655a549f61545621': (560, '9475fa1656e08b5654e67b2766a9d134608f6d3bb3170729d2b066604b8f4744'),
    '042501f71fabb8548a32737832ebeab47aee9f76': (560, 'c889922cc86f740ec69de27fd7fdfc0e65f33105eb1d7cac9a5bdcaa0d681b00'),
    '9b23f259552c7709a1170637a0d9c3c686c0b478': (560, 'f039fca7d2736fa27f8a0ab6f4ecbba59f38e053f011f9ee7dde884411ac25e9'),
    'd531c77afd40aa2b88f2dc72eca8ab628cae44ca': (560, 'fbd7dfd4b88a5a21ab08dd706dd66a132b92e531795003c04321cc76fb62bd63'),
    '73fb3a8c73f3007e3730a50966cf886483ea74e2': (559, '0284e3e4bca6018f210789af5857c281d39d3c55cad211417febecfc8c85461d'),
    '3eb0452900805ad2857f158dbe74ff10f09cf421': (558, 'ec69ab24def74f6ac893911c1c45ad553bd46b9c5838e377fd418f188d2f70a1'),
    '5a566dbb97e4d213512e6f78ae5586c9f86f7e5a': (557, '5a19b61efd271f9fc8d8b9834448bf2c7c636803e3b8e4f542f3c1b6a01ce0f2'),
    '3efbd383115b868c8321b78c8a8ef0238a3c7e15': (557, '2210f025e40363ed88d517561731050b4eba0febd6df19e7181b8cb770b51f4a'),
    '08f4ac78bad0e577a25f9ea725c238045bd061d2': (557, '78acf3871b10321fc79ba00baf0a6b45bf9e88171cea886a9a5fd07213d32427'),
    '64d530cc869d5760fbbbe2a1e94c866670cf4db8': (557, '0b9462ee1d80d9460287a421dd21cb15c4516134496e0be013407127cfc42d15'),
    '9af3c93f7f7868cb870636ebce17a310b5749f53': (557, 'ed40be92ea8c891c5262a30011c19b3cf2fa7723492b1e2eaf0c1a8363b864b5'),
    '86c41cb978477ae6c74070bcd85f90ce9bc15714': (557, '0ee791855c74ad527af5633a58b86d10f72bcd88de6c283ea1e047343a8f06be'),
    '9dfd52d1422b10e4a197a237bf6fd30b1853cd9d': (552, '6a63fab046a68979ac37a9ee20a663b358d91e0eef564ab67b180f01a8909c7f'),
    '74017e27b0a3663e4c59051a7c2ba60f1197f3a4': (550, 'ca665ac0c537bd696af4f2fb587c2ed051f9679c706f584478b001348e346b62'),
    '5fcde6074c6838f96bd277217a3f1d97eb8ef084': (548, '48a1264e7c1180f3ba14f7ccba6b7b26c4bf4f73117dc381979d6d978ae4978e'),
    'b7f3f1f137a01933ef84231c9c09e67b648bfed0': (548, 'f0d9f317f2932e34e105197b48dc8bdeb6d279d47330bff08eeaf933b1da4b29'),
    'dc029c3b915e6c5ba8691c833881b7f2b92529ae': (548, 'd446bcfe00d2e4022acaa384b79ff23d11106998cc65b0b3a04f9c81449c6fe6'),
    '777b52872f78e8846b000e7bd66805ed353fdbff': (547, '7fbdaa94a264733fef5e27831206fda253ca7285322f75375f292bbd42c68bb0'),
    OMITTED_FEE_PREDECESSOR_REVISION: (545, '0e584a8c140a290efa4614a3d98e384a0f372ea25b1f5a547cbec0fb4f2746d3'),
    CASH_PROOF_STORAGE_PREDECESSOR_REVISION: (545, '450d79cca1aa3c7c829b8ec241675ec66d975cb0e39c7fcf869630127e84d8bb'),
    CASH_SCHEDULER_PREDECESSOR_REVISION: (545, '0eabfbb7c93803c7bce9378bc1d53c179aefb5cca7dd08b1be79099936e6363a'),
    ALPACA_EVIDENCE_PREDECESSOR_REVISION: (542, 'f2d3ab8c46ce7225dbde685b08061d0f0e99ed72411e3a596f34c067d92efc90'),
    'e4ce75c6ea405d54bec7baf9171a5399c5bc0959': (542, 'e462b1d98621c268179016739ccedaadd442949f41926c709c71450e3959ef49'),
    'e3358c76e7d8f5645b8e04e6203844d1f0b88fd8': (542, 'b7c89843af71abfa45202fddc2e3a821d2a9b5e75641f0ab75fecd1a2f954ad3'),
    '2cb54c540d230a908a8b015bf0154db7e56f04f2': (542, '1a2b058da54ad5021c793c96e97e3fc6ec99ee16117385734ecb412f5b5dd5bb'),
    '94c621d1b8d92252c05759399224aabf98103001': (542, '2cd4cc9aacb96b7b90727e7750a7ffc2a2a6836ad21d740ddfaa6c23926760b6'),
    'c90e336a934564d499797e57ebf43189d40536e8': (542, '9201af6858e0aef6db23bc179b4921345332db6d152a486a571d800d3f093635'),
    'ad334db4ad7a03898b2c99bed84697061b100f07': (542, 'b364d32e185951281940176132e0f14a8ad18115f8b60b57b43f8dd511bb438a'),
    '53780fbdb64dc6ef0907d9739784105c4d2fa57b': (542, 'fe6caa44a57ae81a1ff0beaf050255f7e8e19d7075d54a084787a4bceb1fcfef'),
    'ce075e38845c15c9233798bb3977dea996ebad37': (540, '08743a49eb0a989c25899d98e9e2d57f88f3c3bd68e64be805536cd1361febf5'),
    'e2ea056576d8f0caaa2f9a40afb1dba71dff3b7f': (540, '7e1ce1ef378cfb308dcee66251cfb97ceeb88f93f34f12a82ec3c35c990fe5e4'),
    'c1c971daf1854dd9c065ad0d267c6bdea5993167': (540, 'f0d011dfe8a8180858f5cda9e0b6c25fcc65e8ecb28011d441a3e1bc160de941'),
    'd552697bac80b7ffd43bf22116ba3e0a52cd84af': (540, 'c6469d7b2c910f2719dca2075f3b8eb2cd4d4a20088604f5304189512764407f'),
    'e6a0cfb423c1e1e60afe194d3865c40df98450bc': (540, '725e93217854edf9c9a9ffc80da345369305771ccf8993173401fc6dc73d0484'),
    'a88a403bfe8fb1a5c3dfa13469c84e190e9183f3': (540, 'aaa641cb5e9099e817a1d447a94152b4230cc9d4f294950559ecf30e3e50dbd4'),
    '2a343c5427579464618b0bb622c13dd3aefe311c': (540, 'f80efe02712ac1561219a04799eb0db4aeeb7d9668b8af961c3d4fc2e0df4762'),
    '8c99a398c611d55bf61f79b1454ea7aeb2f8ed3a': (540, '09ed636ab71dd74d1f1af459df15d6119b3138749f480e6a768f6a6998d67bc5'),
    'bd25f16d5b05d46b6eee385dde5617b3182207c2': (538, 'b6bbc0c78d5da1bf26a3ceebd1ef2b26dddee6d6014988847d1ca1c67517b078'),
    'ba017fc71bcf2e7da48a46790d30579a84cb0f1c': (537, '3f0c03c819637bd171d1693f01a1fd5cad9b27257dd9b2e250ec981ccad4e64f'),
    'f84353d3d8330ead7e1242dc3166749523093799': (537, 'e4fee61670045db38ffee09af30f18c156d6b5bfdfc4119bb3e1c0365bb1ed6c'),
    '1b4bcbfc7587927b7dd8a098315a65802dd7691e': (536, '75cf6c9ee8cdc7d42f6d3e5f22fb0f39de8ffb5e9c2494ed63d79e3fdec0c427'),
    '4e4c82b8caf4acb531c9c3777b1c1998201175ed': (536, '8ff4f5d959c14fa81d57e9a04c52c0d1f14e2d6e6f64e6a4c78c751a13c1d0dd'),
    'e6db7ed534da35dbb198b197431d0a2cda20e33e': (536, '87a9f69398c6cbccf05d894ac955a74b05c8bcfe5d29f018b4141190e8888a7f'),
    '98399524bf6af809e82ebe10225852ecbfdfa436': (536, 'a944b0bd0da440bc1dc62069568384bddc1c86ce01a8f3f1dda201f7065d4308'),
    '43c9691fc4a8ae5c414c590a8f374f56c108abf8': (526, '591c1b200c1bbcded4c54050f11afd5935ed51cb3f7e89ed806d33acc596f22e'),
    '2adeda3b18e9323827e9d12e8782034c3ecc3e55': (522, '68afc6c589a3dd86ba57dfcbbbed6704ee67654d07ccc239a8965eb724f27330'),
    'd1a69a70edab39a5f3be48030bf141e2f7795d19': (521, '94af499c314b0950325fdb17ebab0aa6006998704268bd1b728fbb116715a69a'),
    '730c354bb1651083a2958a93ceeab7a0fbc437d8': (521, 'c97c93a1149f3673f2812bd60932aac196f53304f3e6f2f9237b049971cdd006'),
    '45a64743b9a17e4be6f73e0b0da365d64f6be17f': (521, '29e7a5f22228cee7e1a81daee3ef68dcfcac5613635d7eb5c72535494b32cc71'),
    '352541b3c524f37e9ac3455039f5902ad6b68606': (521, '0c8a96cd5b0a97cbef9d9fbe71a2cabdd3b687c435eea368b1cb55794bde30d3'),
    '847b08336d79b314b1d05d55df7c428a6dbf82f6': (521, 'a7f22a9b794e06778ed280070eb5d584389966bb41dcfc5fabbedfc5f4f7c9c2'),
    '5672debba700aaad8d44ebc73ba49737268c3c6c': (521, 'ca6ba24c588b909e47f1c02caa02f6daa6aecf9a05f530b44dc7e186fd205e06'),
    '830357d275762ef5252afa67c8de813308c69308': (521, 'e2a14813034d883c3c4f26a8dc8436a4461689642c194050e8523468449691a0'),
    '7e22e0a071f7a55f16615232247148590b24ea29': (521, '68367fca4c480d7756850dd1abf96ed5b0e5794137383b8b4126c6ae103c0272'),
    '021afd0b92437f5f638a6ba27d63554ecec93a0a': (520, '72e1ae5fafcf733ab99b49b54cbb5636b27e5c7792450e0ff783c98d93b11051'),
    '5c15457a2b5a13a59b0601954758f952f4843934': (519, '8f48c75e95ec0dc14cec23adb55446aa2a22ab1237fec2b9fd0a60487f841f6d'),
    'f134070734b4203029f7c26214a10058f662faf8': (519, '9454add0e87b68a13186fee668464b9231ef0c8149ef7e290794d6376366e3f8'),
    '420a860a07070ab342864fe1dbb3d9ac125fcf71': (518, '205459182de766e0277dd2bfd78800115b9ade721f2486b80fbbeecf32b7e16f'),
    'd8fc8b6262c8ed666fa33cc1828687a09ef73397': (518, '5cfd45a0f5a56499cd979a00c052ffb3521daa6347bb375b6a2cebffd0dfb343'),
    '1ea036053ef137d569933d0bc7522880b4e6952a': (518, '4e14260e4b3ebf93e9a191535f82130c08d02c515409ceb11aaa78b7b747a494'),
    '41fca503c512903da324994c944ed2f94536b110': (518, 'fff4e4a785185d51611de0dd58f84b3eebf6512a874e66179821539f721dd2c7'),
    '31b9a0ef0eb194dc8cb73177a9d6b890722f1d3a': (518, '23b1829e0f86d1b6188f0e1d7e03204831dda0ee9c8556041bf2bec30ea0c4dd'),
    '212d2ddcde19cd6d823eddb7e5df5c6dbdf6b6fb': (518, 'c2fc0056744badc67f500aface05c66cc979953b6dbefdf8932658c4aef02705'),
    '2ce46a8a717d2f10d2a0395fa3fb8c46e343fe1c': (517, '897fe10236abe7c4f6cf7dac90f6cd5eb8f7b72f108a17a2e7975d264b9d2962'),
    '38568fdbaef2e40d4497a1b6873c9c5e163ffa8f': (517, '208ec275197fbb6e4427fbee1cf14dd29040a8358ac96ab1bc2ef6277729bc19'),
    '91ff40be1caa7f44d6fe2de4f784b22d8308f83a': (517, 'f8d898354c1ceb8c30de3ddf4e4bda92841050761187f4c556ca719f042fb65f'),
    '72e64e763e945dfa3ada3e32e8999e1d7e39719b': (516, '042c4d113ab8216249c89344011159f9fe7a2f5f4567c7f4edc45f9b0669a509'),
    '360f66800d93645d3872ecb561f45a27c6743a9f': (516, '87513e09cffebfb4e5985178ac66629a2c2327583bb9575498cedf6ef0a8670b'),
    '187b05442f3e3ca4eddc5b489678d8392109c7b4': (516, 'bd22b6e7c9e0c942ea10ae3491e8daf35c1bf764746890fa32a981f1f4745c0f'),
    '2d98639767fe9c96fa9cffd01806aa4b71966c94': (516, '624705d5802cf181e31e919256a9ea056bf906572c77c9919814686ede7d967d'),
    '983de73b521c3c61a601e490e020afc0bd14cde3': (516, '45ed19db0487a7ba7ebc19ba0a6234dade90283cb5d5a6ca3e00b486574b3836'),
    '23d4b06ddb4d30a5a94e029c478ba332a00b4370': (516, 'b264770fec70847990031fe632a235df7429aaecf4af0a2f34c37df2788612a1'),
    '18e833b7d325645479095f2081f46bae99da74a4': (514, '5ab8a48641f0d640b3a66c93d1fbe3a5c51f0778116dcd83bff776b61ad099fe'),
    'af0ed1ecc9a57e6ffe0a4fae53fd3df7c2954511': (513, '3e0d032954ab2a170d2c0822358e4a238e79948ca3bad3061b903849d212e4e3'),
    'b9f9c3757c144ce9d2785d946eedf49bc2a60cf1': (512, 'ceafb58011fbf13a20be8a78c4ae41bc4bdb6c9e61ccfafcebc8435530921495'),
    '9a3ef0cb894077d0160d9b96c5169c4ed8896f5d': (512, 'd8429a6e40d7af0f6fe98d4377d400c503ae2f2a2fe2a96577354e4305ccb6b9'),
    'e2a4e5450fdbf66d91808d074d12d8a2c04017e7': (510, '1a5f840e645c0363f2f7f703916fe4e006e168306a6d2ee404a3fc24637cc071'),
    'd71c6bd458620680a5a6285a1b6cbfb8ece8c20b': (509, '52d13b8199aa0ad3ecb0386a3d405e75a10cbc8c087113b5b22afb4af3220415'),
    'eb71429dadc07127eabc0f465c491a86efa24cb6': (505, '53bb8c66b2adb34415e71a8065eeca19de0f67ec12c4a88d05c617d43615ab80'),
    '5a5331d435705f23d2b6d6228a6ec8fda8c94979': (500, '1d0a33e3a6b3d31b754f5f72a12657cca7f04a84ed1bad4131dda1326001fa06'),
    '0f26fdb21123ae8677b933bcbc71250715cfcff5': (500, '522fc3adfb1889179c7ffa6a0341a909ec3adb34a6d898a6264e743b797ce7a4'),
    'd76e8281671fe26319aec839a603cf89341baac0': (500, 'd853b854c38ce7aba19eafef3fa3f486ab252798b219afb253c004707ae4e969'),
    '2adefdf5b625d3969a71255dd89a849157fd6b76': (500, '766258819c70f7cc43b4cd0e7dff8e466933460d3010cd2e8b14bd2a4fb3c86c'),
    '2a185a434347451c33f6649105f1feba8c06290c': (499, '19d2612d82201c668fcf338f7c13c06287760eba8798cce5f2dc881105f24fab'),
    '4ce1dc299dd781fb223f5b8b59c3beff0fcddf95': (499, 'e9f2380588311f59d6ec70b9c27da79fafe17f79852959ae34c5ede247195551'),
    '3603de84ef193e0e07f6fe6adfbde410418af204': (497, '1950aaf9b930185c9afe595483cb2dc32a777fda67d48626a17e589fca41c30e'),
    'd0a9bb5f1c5ce4321c4ffb5ea838061239ad925d': (492, 'ecd02b17d48e59ecb5d8a28096a1a8d696b10735c0d614a0956feff371b1fbd2'),
    '166dbb44d2acbb5ea7bd72baf3b7bbbf2efd2a33': (491, '735ce012736a0ac68b16cdb4d856b775056413a2b01e92451f64aebca45692bd'),
    '068e378f7e53a8cb99fa2ce380ffffd40ada7acb': (490, '3d9be3ac03a7a000e7bef6c05f4a18922c8ec48c6464abede57c9d1994a7acf9'),
    'afff7657e386cccc1f985efb8f3fed130d3f7195': (490, '896c6dc152907c4e4baefaf229274838ef4aff272238653b8469a09888dc5203'),
    '3afc2f5302ffd63008585a3530e6ed7634c06ccc': (490, 'ab589e0adfa53b7233ed15fa5207da8aa16b2d964f7f325f46dfa93d088a1f5e'),
    '4563851899ea5eaa157ae1c82e9fe72d2d298e2f': (488, '6beb79df5cfdf84d9ba1a266e413fd13254aae06bbe07578bcb92451d93fba8c'),
    'abd7b1d6f992d063fc3a4354ff29d0052cec6ac1': (487, '0eded3cf0003e3fcb0f8b91a688c36fc5c5040eb0ac5a4219cac66c840be6011'),
    '69b4a78a25610bf4aaee27eb4956a0611d26d124': (487, 'd5df2fb47567677e07ceb1e67862842ecb7ff0b6e148ce381ab3708f20a99dd3'),
    '566a36819d7aec0d9f64cebf281fc9c20c5e086b': (487, 'a5c1ad2c1bb71fac4d780f6919e0efb34e1384d3d67d2fbf17a48b3893325039'),
    '24a48a282b0529bcacff71e189700edf16963ac5': (486, '743160b3dfe523a344830aa92ca62bdd25a3b5477e7120391bee417988513acf'),
    '93f2acb4fc328b1ad47da34507d0222910a5de6e': (486, '4f538dba9d714640731856d4d2602324dc451e057f78d2da2bdac4a07d1fa07f'),
    'f410b91916dd56ae0b5420aee35bf31eb6cf958f': (486, '2c25f1e0fd9a54224d336f9f3309478ae9c383783e75cef36cff9d25957f7ddf'),
    '5b760ca4aee27759d1aa1cf164d439b85b58646a': (484, '250899fc2666b19234ae81a227540ef09abc2763a559bcf637207f98c745fb8e'),
    FRACTIONAL_RECOVERY_PREDECESSOR: (484, '40f13e7bd41e54510d4b55706e0ab69b9bf302b891c79ad192742e3ed2a91eb8'),
    FRACTIONAL_SETTLEMENT_PREDECESSOR: (484, '530f88574bf9c6b114e9be61bcf16a8edcc84fdb239198e1f831559f75fecc08'),
    FRACTIONAL_LOCAL_PREDECESSOR: (484, 'd4602f4223724f1b58713c0bddc010c0d149b8735a3b17eefa3165ea1db07e77'),
    FRACTIONAL_INSTALLED_REVISION: (484, 'da2df8d1d087682342464e8a9f2c5553fcd987c37d99c889c8e5506ef2d14eee'),
    ORDER_AMOUNT_INSTALL_PREDECESSOR: (483, '53e73eacb67b9c0ae18a264b8b4e3ce2b1b52e2d6ad210e5f736b1cf4a153a10'),
    NOV13_INSTALLED_REVISION: (477, '57b631f4b8320a19c8efa6dbb99dfd15ff3a9852f7fc0f0b07565e353977af99'),
    NOV13_CLOSE_PREDECESSOR_REVISION: (477, 'ee5019fc2738ed6d39b6cf5cdb63e7fdd8749177dff8ac525c2fe0ae47e87a70'),
    ZERO_SHARE_RETRY_PREDECESSOR_REVISION: (477, 'f4debda5997d32763f75dec7b301391951d54ce600fdec9d59929b33245a762f'),
    FRACTIONAL_PREDECESSOR_REVISION: (476, 'a765d57aaee204f0e5b734fd6d34ef8092ce4c4c4d0ca29b7f9fdf9b158551d2'),
    NATIVE_FEE_POSTING_DELAY_PREDECESSOR_REVISION: (475, '9b8784f7b1a97757c100fc3ece7fee0969712b8d5e4badd1bf726ff1cf345f28'),
    ROLLING_GO_INDEX_PREDECESSOR_REVISION: (475, 'a2b9ae096cb8bb52ea61491fc793cdabddf3d0a52b4b2a6ce42222b0b0d31e72'),
    OPEN_CLOSE_DASHBOARD_PREDECESSOR_REVISION: (475, '5d85fbb62053aca94a44a3db971876efd826b6ed8027b98da14826e3b3f8100c'),
    CASH_CORRECTION_PREDECESSOR_REVISION: (475, 'f95dd91f021b25965c8307ed90f636edc6bb66fe4f5a1c65e2591933bc98ea11'),
    OPENING_RECOVERY_PREDECESSOR_REVISION: (475, '129def6620017e734a6733dd9cfc541f8fd9a12f52f8227c9f3737e444d5f1fe'),
    BACKUP_HEADROOM_PREDECESSOR_REVISION: (475, '43794042e2f39be91712bbd5dfe764a411976fa8b9105a9a83b9cc44c634d151'),
    SIMPLIFICATION_PREDECESSOR_REVISION: (473, '6e5c9464b95d991f8af2887e22cddaf3f3348b0c5deb0ade7dd960208f811772'),
    CLOSE_RELIABILITY_PREDECESSOR_REVISION: (471, '9b7907bf1bbd7080607802f329604e7c554d3d5da6ae005cfa2532ca7129ef43'),
    MARKET_BUY_PREDECESSOR_REVISION: (469, '082bc5ae6789dea75a193b4c49ba51b3e1123b49505bec62344de151afa09544'),
    OPENING_STABILITY_PREDECESSOR_REVISION: (469, '81e23cc8b17e0ad3b754e1b972b2bbe3f3927419fc19115ec0e6dfd15ad1f0e5'),
    BACKUP_MARGIN_PREDECESSOR_REVISION: (469, '3cd7fe2e6195939cec67a2e459ac542b6b30ba24b0ca7f9226bc4467f43e1726'),
    BACKUP_REFRESH_PREDECESSOR_REVISION: (469, 'a7b294d88bdcabf4499ddbb00d07bb4946ed82b086571133cb4c0596c3daeb11'),
    CLOSE_ROOT_PREDECESSOR_REVISION: (469, '890c1546a6ed20243517e263d5b6755e8e89039997fa7447aa4eef30dc20a702'),
    INSTALL_CRITICAL_PATH_PREDECESSOR_REVISION: (469, '1e01510061f93445999f81fb503d70255e46be3fc46a40337a1886a28bc7ce9e'),
    RETIREMENT_RENEWAL_PREDECESSOR_REVISION: (469, '361372ad62cdb8b567089cde38da4ef09da1aaa293d33b1a7606e7eb175fb9b5'),
    TRANSPORT_RESOLUTION_PREDECESSOR_REVISION: (469, 'd91cc2fa70a92fc893a29571343b767776d82d1a863c8efe4ca38103a7344e55'),
    OPENING_REPAIR_PREDECESSOR_REVISION: (468, '396f96370ede595c548245f042315e7b016a2ff96a339d1b40ad0c90472f3895'),
    MAINTENANCE_CONTINUITY_PREDECESSOR_REVISION: (468, '229d162def187d350ab21e6b2f1ea92647a6b36291d4cfed532859dc8a5d6747'),
    BACKUP_DEADLINE_PREDECESSOR_REVISION: (468, '646f1551ab2cd51e61c69e9d528b1979cf5a1dc6f861e1a1d842514f757f9e61'),
    INTEGRITY_WORK_PREDECESSOR_REVISION: (466, 'c4cdbfa7dca223924b047587710750062eec1dd107c38e2964bc1ec125dd56bc'),
    ACCOUNT_CLOCK_PREDECESSOR_REVISION: (466, 'f24c3543ce5b2f25d63d409b5d9b174b4273ec6fafe6fc4a817c4a9952f33332'),
    CLOSE_TRACE_PREDECESSOR_REVISION: (465, 'cf1c4270e33e79725188018aa7b15a6b27a0c814d86784c1a9050bc5140866b3'),
    DISPLAY_SEQUENCE_PREDECESSOR_REVISION: (465, '108be080769643dac94a1f092633adb38661b52c6776ef7a999df9ad51a7be05'),
    DISPLAY_DEPENDENCY_PREDECESSOR_REVISION: (464, 'e9bbe9e5df9acd4d8c0397112d8b5ec9ea7640ff70d926b4a8ee1ba6f609cdf2'),
    BOUNDARY_DISPLAY_PREDECESSOR_REVISION: (464, 'a8e082c1ae48ad56927d8a1a1c867eec25e59a1b67546685f71a4bb5b751969d'),
    OPENING_OBSERVATION_PREDECESSOR_REVISION: (464, 'cfd26b1b2fe1b6ec122d9f74f3c80ce9a34b2425fdb5827c2a52ff75249f63ee'),
    BACKUP_RENEWAL_PREDECESSOR_REVISION: (464, 'b8dc59db31e58612c7d3f633657f6a6558b5fde01af5881c28eae293f1f6c26f'),
    PLAN_WORK_PREDECESSOR_REVISION: (463, '17e4297b1d60a397b73994d8259252d8fd9275beb0f2657816fc357301a3de9b'),
    ACTIVATION_HEALTH_PREDECESSOR_REVISION: (463, 'ec90eb9779d0ea2b0b3c7a65dd4e2219347c9809c54a610a08e6f2716dc4f4a5'),
    STARTUP_PROFILE_PREDECESSOR_REVISION: (463, 'fbacab07df6d2cc5410ad2e3ec3825b7e50a576ab2be0382e8dc37da123e8a5a'),
    PANEL_PRESENTATION_PREDECESSOR_REVISION: (463, '9385294419b070cf3955f0cc3eb3370442883f8113b8cc4dd8f5b64beece4d4f'),
    WORK_COORDINATION_PREDECESSOR_REVISION: (460, '09c34f464748a92aaa11f6290b34d3fbd0fdf699f5b3e7372bb1b865b42d08f2'),
    IDENTITY_AVAILABILITY_PREDECESSOR_REVISION: (460, 'e7d7971f85feb8e4432589d06cf796e4395dc2b1c2d7eddf4f5f38877d5ee73c'),
    LIVENESS_PREDECESSOR_REVISION: (460, 'f736ee435a581843342b64420e371ae1e8169d138121aa6454fc623437f50581'),
    READ_COST_PREDECESSOR_REVISION: (456, 'a51ce3e5b875a0e359160d9e76e73b50156fba244411546e741a14f4839d0c46'),
    ROOT_CAUSE_PREDECESSOR_REVISION: (456, '7706a3683dbee27c684291f520517f2e6f2447f3de4662dbd9b7b3b111692929'),
    DIAGNOSTIC_PREDECESSOR_REVISION: (456, '92dcbcf6559efb0d19476438dae0a653850d44afc7bb7dc7b69294b38f5035b5'),
    EFFICIENCY_PREDECESSOR_REVISION: (455, 'abe9a2628cc3d46e43a73e9b811e5855c89f3af74619aca87fd765402c8bfc95'),
    STARTUP_PREDECESSOR_REVISION: (455, '5470089498b2e6341865fd5483732c07f347e0019de71376dfdbbc8b2121c344'),
    FEED_DISPLAY_PREDECESSOR_REVISION: (454, 'c3eb52854101901c854cdf84b944ba5e0abcb0e077824ded15ca714b10161eab'),
    CHECKPOINT_ACCESS_PREDECESSOR_REVISION: (453, 'f4eaa5729cee9c2ce5794e4fa334c945dbf2ab2cadd55a77aa35a8b1abe61121'),
    PREPARATION_PREDECESSOR_REVISION: (451, '9888f64b30c02da6b06091c52a6961d91282a5473142cdf4519b865bc6459f46'),
    LOCAL_PROBE_PREDECESSOR_REVISION: (451, '2778b44660897768e9f808e4f26ac16847e158feba06f3b5187a3ab9defb8552'),
    PATCH_PREDECESSOR_REVISION: (451, 'ea3e4e163241a2075bf5b49fa965b384e65bf2f8456a7e346e0fe8bba38978f8'),
    OPERATIONAL_PREDECESSOR_REVISION: (442, '18de9f4c50f1695aeaa11cdc59081267ab1274f318ab9abc3e470a568ad48e42'),
    VERIFIER_PREDECESSOR_REVISION: (442, 'db2228d6def65283cb75ac3da8f3250a99fb3f180600f9fd9e52b46cf6da0ee8'),
    PAPER_RELEASE_PREDECESSOR_REVISION: (442, '95b41c4029df447215be2f04bcce5a25c7a4fe629e130cc37a673badc22cedca'),
    DASHBOARD_PREDECESSOR_REVISION: (440, 'a84f981e687970d230b197025a0b4260e9587aaf6381a7ecc64022761cfa02fa'),
    RETAINED_REVISION: (421, RETAINED_SOURCE_SHA256),
    PREVIOUS_BASE_REVISION: (422, '85f353c936459255c048aedc366272ca4c6f3053f654a006da61a42af2688352'),
    REVIEWED_PREDECESSOR_REVISION: (434, 'a8b6cce6e00654f402fd74735b66e0711331c44b3ea171e0241a40230b4096a4'),
    INSTALLED_PREDECESSOR_REVISION: (434, '85165e291f835307e86d45a1c678d44529ce42d1d46713614147c676ade7c47b'),
}
STRUCTURAL_PROFILE_SHA256 = '139d811983db0777eb6a92949e7e6adbe1c12d063c05d40c461f918cc741c5a0'
PROFILE_SHA256 = '3f2b50692b4a60abc8199a9ede7a9b12220d958c22dd3ddc55d5a8bcdbff6d19'
PROFILE = Path(__file__).with_name('url-selected-trading-transition.json')
_SCHEMA = 'sentinel.url-selected-trading-transition/196'
_SELF = 'url_selected_source_basis.py'
RETIRED_PATHS_SHA256 = '1f47d0d6aec42d0e4d59c4e996d25794330a37237cd2d923fb9748d543b2a7db'


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('URL_SOURCE_PROFILE_DUPLICATE_KEY')
        result[key] = value
    return result


def _source_map(value: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(value, Mapping) or len(value) > 1024:
        raise ValueError('URL_SOURCE_MAP_CHANGED')
    result = dict(value)
    for name, digest in result.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            raise ValueError('URL_SOURCE_MAP_CHANGED')
        path = Path(name)
        if (path.is_absolute() or path.drive or '..' in path.parts
                or path.as_posix() != name or '\\' in name
                or '__pycache__' in path.parts or not name.endswith('.py')
                or re.fullmatch('[0-9a-f]{64}', digest) is None):
            raise ValueError('URL_SOURCE_MAP_CHANGED')
    return result


def _closure(files: Mapping[str, str]) -> str:
    return _validated_closure(_source_map(files))


def _validated_closure(files: Mapping[str, str]) -> str:
    """Hash an already path/digest-validated complete inventory."""
    result = hashlib.sha256()
    for name, digest in sorted(files.items()):
        result.update(name.encode() + b'\0' + digest.encode() + b'\n')
    return result.hexdigest()


def unpack_history(value):
    """Resolve canonical indices into independently authenticated fixed-anchor deltas."""
    if not isinstance(value, dict) or not isinstance(value.get('retained_objects'), list):
        raise ValueError('URL_SOURCE_RETAINED_POOL_CHANGED')
    pool = value['retained_objects']
    if (any(not isinstance(pair, list) or len(pair) != 2 or
            not all(isinstance(item, str) for item in pair) for pair in pool)
            or pool != sorted(pool) or len({tuple(pair) for pair in pool}) != len(pool)):
        raise ValueError('URL_SOURCE_RETAINED_POOL_CHANGED')
    used = set()
    records = value.get('retained_predecessors')
    if not isinstance(records, dict):
        raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
    deltas = {}
    for revision, record in records.items():
        indices = record.get('overrides') if isinstance(record, dict) else None
        if (not isinstance(indices, list) or len(indices) > 1024
                or any(type(i) is not int or not 0 <= i < len(pool) for i in indices)
                or indices != sorted(set(indices))):
            raise ValueError('URL_SOURCE_RETAINED_POOL_CHANGED')
        overrides = dict(pool[i] for i in indices)
        if len(overrides) != len(indices):
            raise ValueError('URL_SOURCE_RETAINED_POOL_CHANGED')
        used.update(indices)
        deltas[revision] = {**record, 'overrides': overrides}
    if len(used) != len(pool):
        raise ValueError('URL_SOURCE_RETAINED_POOL_CHANGED')
    result = dict(value, retained_predecessors=deltas)
    del result['retained_objects']
    return result


def _expand_retained(anchor, records):
    """Single-level deltas share validated paths, never independent pins."""
    if not isinstance(records, dict) or set(records) != set(RETAINED_PREDECESSORS):
        raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
    result = {}
    for revision, record in records.items():
        if not isinstance(record, dict) or set(record) != {'source_sha256', 'overrides', 'removed'}:
            raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
        overrides = _source_map(record['overrides'])
        removed = record['removed']
        if (not isinstance(removed, list) or len(removed) > len(anchor)
                or any(not isinstance(name, str) for name in removed)
                or removed != sorted(set(removed)) or not set(removed) <= set(anchor)
                or set(removed) & set(overrides)
                or any(anchor.get(name) == digest for name, digest in overrides.items())):
            raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
        removed_names = set(removed)
        files = {name: digest for name, digest in anchor.items() if name not in removed_names}
        files.update(overrides)
        if len(files) > 1024:
            raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
        result[revision] = dict(source_sha256=record['source_sha256'], files=files)
    return result


def _normalized(raw: bytes) -> str:
    normalized, count = re.subn(rb"^PROFILE_SHA256 = '[0-9a-f]{64}'$",
        b"PROFILE_SHA256 = '" + b'0' * 64 + b"'", raw, flags=re.M)
    if count != 1:
        raise ValueError('URL_SOURCE_IMPLEMENTATION_CHANGED')
    return _sha(normalized)


def _profile() -> dict | None:
    if PROFILE_SHA256 == '0' * 64:
        return None
    raw = PROFILE.read_bytes()
    if len(raw) > 1_000_000 or _sha(raw) != PROFILE_SHA256:
        raise ValueError('URL_SOURCE_PROFILE_CHANGED')
    value = json.loads(raw, object_pairs_hook=_pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite profile')))
    value = unpack_history(value)
    if (not isinstance(value, dict) or set(value) != {
            'schema', 'authority_effect', 'base_revision', 'base_source_sha256',
            'base_files', 'candidate_files', 'module_sha256', 'structural_profile_sha256',
            'retained_predecessors', 'retained_anchor_files'}
            or value['schema'] != _SCHEMA or value['authority_effect'] != 'NONE'
            or value['base_revision'] != BASE_REVISION
            or value['base_source_sha256'] != BASE_SOURCE_SHA256
            or value['structural_profile_sha256'] != STRUCTURAL_PROFILE_SHA256
            or structural.TRANSITION_SHA256 != STRUCTURAL_PROFILE_SHA256
            or _normalized(Path(__file__).read_bytes()) != value['module_sha256']):
        raise ValueError('URL_SOURCE_PROFILE_SHAPE_CHANGED')
    baseline = _source_map(value['base_files'])
    candidate = _source_map(value['candidate_files'])
    anchor = _source_map(value['retained_anchor_files'])
    if (len(anchor), _validated_closure(anchor)) != RETAINED_PREDECESSORS[FRACTIONAL_PREDECESSOR_REVISION]:
        raise ValueError('URL_SOURCE_RETAINED_ANCHOR_CHANGED')
    retired = set(baseline) - set(candidate)
    if _sha(('\n'.join(sorted(retired))).encode()) != RETIRED_PATHS_SHA256:
        raise ValueError('URL_SOURCE_COMPLETE_MAP_CHANGED')
    sealed = structural._profile()
    if sealed is None:
        raise ValueError('URL_SOURCE_PREDECESSOR_UNSEALED')
    expected = dict(sealed['candidate_files'])
    expected['structural_refactor_source_basis.py'] = _sha(Path(structural.__file__).read_bytes())
    retained = _expand_retained(anchor, value['retained_predecessors'])
    value = {**value, 'retained_predecessors': retained}
    for revision, (count, expected_sha) in RETAINED_PREDECESSORS.items():
        record = retained[revision]
        if (not isinstance(record, dict) or set(record) != {'source_sha256', 'files'}
                or record['source_sha256'] != expected_sha
                or len(record['files']) != count
                or _validated_closure(record['files']) != expected_sha):
            raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
        if revision not in {PREVIOUS_BASE_REVISION, RETAINED_REVISION}:
            if not set(record['files']) <= set(candidate) | retired | {_SELF}:
                raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
        elif set(record['files']) - set(baseline):
            raise ValueError('URL_SOURCE_RETAINED_PREDECESSOR_CHANGED')
    if (len(baseline) != 422 or _validated_closure(baseline) != BASE_SOURCE_SHA256
            or baseline != expected
            or _SELF in baseline or _SELF in candidate):
        raise ValueError('URL_SOURCE_COMPLETE_MAP_CHANGED')
    return value


def predecessor_views(actual: Mapping[str, str], *, previous=None):
    """Authenticate the candidate once and return its predecessor and base views."""
    value = _profile()
    if value is None:
        return actual, actual
    expected = dict(value['candidate_files'])
    expected[_SELF] = _sha(Path(__file__).read_bytes())
    if actual != expected:
        return actual, actual
    base = value['base_files']
    for record in value['retained_predecessors'].values():
        retained = record['files']
        if previous == retained:
            return retained, base
    return base, base


def predecessor_view(actual: Mapping[str, str], *, previous=None) -> Mapping[str, str]:
    """Translate only the complete sealed candidate; retain actual identities."""
    return predecessor_views(actual, previous=previous)[0]

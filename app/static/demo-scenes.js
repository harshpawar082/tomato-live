// Three deliveries in Gwalior. Each route is a real road route (OpenStreetMap data, calculated once
// with OSRM) stored as an encoded polyline: a rider's way to the restaurant, or the trip to the customer.
const SCENES = [
 {
  "restaurant": "Chambal Tiffin House",
  "customer": "Asha",
  "items": [
   {
    "name": "Masala dosa",
    "quantity": 2,
    "price": 120
   },
   {
    "name": "Filter coffee",
    "quantity": 1,
    "price": 60
   }
  ],
  "trip": "{i}~Cu~`|Mn@HJ?NGn@[Hc@Ty@EKMa@Mm@Ue@a@u@MMQGG@]HM@KEQKaBoAMMo@g@cA_Aw@{@Y]U]c@m@OROPQLSJWHYHGWEOCKIMOUSQGESOQMOMOMMI[[c@c@i@g@UU]]MKIIWWUSi@g@MOGIES?K@E}Aq@u@_@YSY[Yc@Qc@Ga@Co@?wA?_A?}@GKAMDMHGJALBFJNm@Li@R}@`@eBVo@Z{@FM@Ex@aBDKFSP{@J}@NiATkAHYDQBMh@sBF[VoAXmAB[AMCQOMGKsDqFMQIMKOcGyH[m@{@{B]aAOa@Mm@Go@Cq@BsB?OCa@C[?_@Dw@@YC{BIwDQwFOeECq@Ci@AKAQMcEGyBGcBWwEEc@SqFEuAA_ADWB_@CcBEgBEoAIcCAq@K{CEaAEwAQsEAWLE@V?FNpETrHdCE",
  "riders": [
   {
    "name": "Ravi",
    "route": "k`~~Ckua|MA?CF?D?D@DABADk@n@MIKKMQGDQFAFEj@AR?T?`@AD?V?X?XAPAZCLADAN?P@^@X@ZAV?\\APAP@LFPNh@N`@JJNH\\J\\a@x@]tAi@tAe@lA]j@Q|@Yn@c@d@e@fA{Ao@g@cA_APUFEHAb@B^DPDD@r@Zq@dB`BnAPJJDLA\\IFAPFLL`@t@Td@Ll@L`@DJUx@Ib@o@ZOFK?o@I"
   },
   {
    "name": "Meena",
    "route": "q{{~Cic`|MEROn@uBo@EAuBs@EAI`@Qp@O`@I`@MVMNIDUDO[i@u@[[YOYKYESCO@c@?UGOIKKCMCQCW?QBk@@Y?AAQGKIG]OSKOOYi@IOU_@SE]k@We@eBaDcCoEg@y@u@oAk@WQ?U`@a@SGEIb@o@ZOFK?o@I"
   },
   {
    "name": "Imran",
    "route": "ka__Dyn_|MQfAEJE@I?oA]}A_@[I@GFy@RkC?KAQCKGGq@SKAIBCDCHCJ_@Mw@[VWxBwCtAgBNMLEX?hAFtALtCd@d@Fj@FJ@\\@|A@vCAh@CPC\\GPG|@Od@Mb@URIVSX]X]Xg@`@Et@Gd@E`@CXARAR?\\@x@AN?jAC|@Cf@Gp@Ip@Md@GXGFCJCJCLGJGj@_A^c@RQ\\KVClBEPATCTGNGRIXMZOTOm@iB]sA[iAk@iBESA]FuBa@SGEIb@o@ZOFK?o@I"
   },
   {
    "name": "Kavya",
    "route": "ch|~Ccnc|MP?hDHF`B?Zn@RDAF@DF@HEHG@AT?Ba@`HI|@Kf@k@jC_DdTAR?TDXLPFDHBt@NvBn@lCr@hAZLILGN?NDLHFNBPAPENKJMFOBCA]j@i@hBIRs@bBGJoB~CgC`EIPGLKR{@hBDh@JPDTATETKNOJQDSAQEMIIOGOAS@QiBeAaDcBMGgAo@{BoAIE}BoAWOqAo@mAo@[IGA?P?NMLGFYXMJYVFAPFLL`@t@Td@Ll@L`@DJUx@Ib@o@ZOFK?o@I"
   },
   {
    "name": "Joseph",
    "route": "{c`_D}tb|M@iAU?AyAJGHGDG@Kh@Bj@@dADL?N?V?H@l@Ah@?LA\\IJCn@QPINAN?d@Dt@JTDb@HLDf@R|An@PH`@NZH`BXZD^FxAP~@LRBPBlANRBLBH@n@HlCb@l@HjAHHGJALBFJNm@Li@tHfCZTVTTHZDh@FdANhBTjBVtD`@VDH@EVGn@C`@?VA\\?b@?f@?ZE\\CXId@G\\AP?F?XD`A?ZBV@H@FJJZFd@FVFTJTLRVP\\p@`BPb@PXNRv@t@HFBBFFDBB@?DAHAD?J?P?NMLGFYXMJYVFAPFLL`@t@Td@Ll@L`@DJUx@Ib@o@ZOFK?o@I"
   }
  ]
 },
 {
  "restaurant": "Fort View Kitchen",
  "customer": "Rohan",
  "items": [
   {
    "name": "Paneer thali",
    "quantity": 1,
    "price": 220
   },
   {
    "name": "Sweet lassi",
    "quantity": 2,
    "price": 60
   }
  ],
  "trip": "}f~~Cadg|M]g@]e@[e@Vw@?IEGIGsBy@@OCm@CwAW?mABEaCqA@CwAA{AuA@k@BS@{@P_BZTrHLvDLvDDbB@VCz@D~@[[c@aAm@_AoBwCOKOKQE{@Iu@Is@Ki@KYK]OQK[YYYw@u@yBcCgMyMaCoC{DmD{@q@UIYIEAEAEEACACAG?G@GDGDC@A@I@KBGBEdByB@Q?YIc@OWkBsCyC}DuBwCwCqDaF}F_@i@yAoBmGsHHMn@u@f@l@|@}@{@aADGpByBz@aAj@m@\\_@T]Pe@`@iCN_@@GJq@a@Qk@w@?EF[EG??",
  "riders": [
   {
    "name": "Sunil",
    "route": "so}~Csrf|MG@e@DJ`CkBXeANaANwARm@sE]gCQsAYsBCMCSi@wDIk@y@kFkDr@VjATdAMHMHQL\\f@"
   },
   {
    "name": "Farah",
    "route": "cs__D}eh|MV\\?B?BABEDMFE@E?CAGGm@k@IEC?E?CBEFYd@CBEBCAEC[Wa@i@UO[G[E]AQ@IFm@x@SZeAtAeCoCSVRPxBbC`AdANPhBpBpG`HdBjBj@j@fAbAZXPJTLd@Rb@Jt@Ht@J~@HPDLFNLzB~Cl@|@PPDWB_@CcBEgBEoAIcCAq@K{CEaAEwAQsEAWLEl@W~FqDhAs@t@e@HLf@jAd@|A^tAx@bCHZDPF^FjABpABtAFtBBx@G@G@XdAB@B?LEVjATdAMHMHQL\\f@"
   },
   {
    "name": "Deepak",
    "route": "_}|~Ccbi|MeAvBk@lAgAtBsDvHm@jAMToAe@mDqAgA_@g@QwA[y@SQGy@S_@C]@[HcBr@Xt@Jh@Ft@?xCCzCCfAGpA[hCMrAOzAGv@?L@VDTFb@V|AkDr@VjATdAMHMHQL\\f@"
   },
   {
    "name": "Lakshmi",
    "route": "_f__Dspd|MM_BEQGOGMOOMKqAy@EEAG@IBIz@h@r@f@NRFPFTDXZdDPlBVBZ@JD@LBbAVfDVpDDJFDJB`@?tA@r@E`@EhAOj@K\\C\\C`@@?EBCBCBAB?D@BB^MbAQlAUhAQREIMKOcGyH[m@{@{B]aAOa@Mm@Go@Cq@BsB?OCa@C[?_@Dw@@YC{BIwDQwFOeECq@Ci@AKAQPAr@AdBA|@CzAE`BMxAKFA`@C|CSXE`@GZIh@[j@e@\\W|@a@j@SUcAc@_Dm@sE]gCQsAYsBCMCSi@wDIk@y@kFkDr@VjATdAMHMHQL\\f@"
   },
   {
    "name": "Arjun",
    "route": "eu{~C_hf|MA?GHEHALE|@AR}@C]Zm@h@WA}@Ow@I[EmBEW@AKIFYP_@XQLmATw@D_@AK?ICQKYQECSKQEgFHeC?e@bC_@~AWxAGHGHEYTqAp@uCV{ATyAPaAIk@KQWSOBoBL[BM@c@DgBLuDVmBNe@Dg@H_ATuA\\uBh@EQUcAc@_Dm@sE]gCQsAYsBCMCSi@wDIk@y@kFkDr@VjATdAMHMHQL\\f@"
   }
  ]
 },
 {
  "restaurant": "Hazira Poha Corner",
  "customer": "Neha",
  "items": [
   {
    "name": "Indori poha",
    "quantity": 2,
    "price": 50
   },
   {
    "name": "Masala chai",
    "quantity": 2,
    "price": 20
   }
  ],
  "trip": "skc_Dm{e|MlByGl@cBAGAK@OBKBEJGNGRGRfAJn@dAbH`AdHpClQ\\hBt@fFD@B@DF@F?FADEDCBC@E?EAMRGJEDGDGDGBG@K?IBG@KBI@s@JaAR_@HWFy@ZIDi@NqARWFg@PMFcAn@UNq@XaBr@}Av@]P[Jc@JQDo@DUJcBHiEFsDD[?k@BE?k@B{BD}BFk@B}@DqABg@@O@w@?[@yB?wCF{ABChBAl@Ah@wAEq@CEr@Ev@KjBAL",
  "riders": [
   {
    "name": "Vikram",
    "route": "kvb_Dyke|MK?y@D[JCGC?I?E?CCAG@o@@KDI@K?IEqAG_BE@I@qBDi@FpClQQ?_CK{CIa@CuDMmBGoBCcAIOCRw@fA_Ed@aBZkAxBiHRq@"
   },
   {
    "name": "Pooja",
    "route": "u{c_D{sg|M{EdKkF`LQ\\_@t@_@r@eAbCIRjA`DlBzGLd@N`@Rr@HXVz@Vr@b@hAVx@DN`AWRIf@YNKDGB?DExAiBVUdJ~KxBiHRq@"
   },
   {
    "name": "Salman",
    "route": "wwd_Depf|M??F?tDlBxA{CjA`DlBzGLd@N`@Rr@HXVz@Vr@b@hAVx@DN`AWRIf@YNKDGB?DExAiBVUdJ~KxBiHRq@"
   },
   {
    "name": "Geeta",
    "route": "oqa_Du`g|Me@o@jC}DFIHCV?L@J?FC\\[Yc@`BgBFMHQ@IBIDEx@}@FMDQ?]@G@EJQGIqHgKq@y@wGiJc@i@CEyHqKkAyA[c@o@y@wAqBgFkHc@i@o@cA}AsB}Cb@}@vDeAbEKn@_AhDGLMXW^_ApAc@n@]h@Qh@GZKnAMhBUpBFz@JfJBzZ?`A@p@Db@ZtBFd@F`@XnCpB`LRfAUHWFI?GC_AvCcAlDmBxGgArDEJe@dBi@fBm@~BCLOCRw@fA_Ed@aBZkAxBiHRq@"
   },
   {
    "name": "Thomas",
    "route": "mab_Dwsc|M[EC@CRCXOFc@p@WNU@{@EOEIASC[CG@EBKHEHCECACC_@CAA?CNsADg@?E?EIQAEM]EGCCGAKAg@C[BOBQBi@BGDCJCNINK_@M[ACCIIsACeAASIuBIoCOqAE]YoBCMC]G]AMIg@KYCIQkAICEACCMAUAGDGBG@K?IBG@KBI@s@JaAR_@HWFy@ZIDi@NqARWFg@PMFcAn@UNq@XaBr@}Av@]P[JPUDM@I?MAUCc@K}@Gc@Is@KcACOIaAE_AG_AE_A@_@@SDQBKXu@n@iBNm@Rw@fA_Ed@aBZkAxBiHRq@"
   }
  ]
 }
];

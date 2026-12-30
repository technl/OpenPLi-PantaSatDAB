# -*- coding: utf-8 -*-
"""AAC-LATM to streaming Matroska, only for the simple DAB+ LATM format.
Preserves the original 960-sample AudioSpecificConfig (ADTS cannot do that).
"""
import struct
import sys
from latm_ts import frames, RATES


class Bits:
    def __init__(self,data):
        self.data=data
        self.pos=0

    def read(self,n):
        if self.pos+n>len(self.data)*8:
            raise ValueError('incomplete LATM frame')
        v=0
        for bit in range(self.pos,self.pos+n):
            v=(v<<1)|((self.data[bit//8]>>(7-bit%8))&1)
        self.pos+=n
        return v

    def rate(self):
        i=self.read(4)
        return self.read(24) if i==15 else RATES[i]

    def slice(self,start,end):
        old=self.pos
        self.pos=start
        n=end-start
        v=self.read(n)
        self.pos=old
        return (v<<((-n)%8)).to_bytes((n+7)//8,'big')


def parse(frame, previous):
    b=Bits(frame[3:])
    if not b.read(1):
        if b.read(1) or not b.read(1) or b.read(6) or b.read(4) or b.read(3):
            raise ValueError('unsupported LATM multiplex')
        start=b.pos
        aot=b.read(5)
        core=b.rate()
        channels=b.read(4)
        out=core
        ps=aot==29
        if aot in (5,29):
            out=b.rate()
            aot=b.read(5)
        if aot!=2 or channels not in (1,2):
            raise ValueError('unsupported DAB AAC config')
        samples=960 if b.read(1) else 1024
        if b.read(1):
            b.read(14)
        if b.read(1):
            raise ValueError('unsupported AAC extensionFlag')
        asc=b.slice(start,b.pos)
        if b.read(3)!=0:
            raise ValueError('unsupported LATM frameLengthType')
        b.read(8)
        if b.read(1):
            raise ValueError('unsupported LATM otherDataPresent')
        if b.read(1):
            b.read(8)
        config=(asc,core,out,2 if ps else channels,samples)
    elif previous:
        config=previous
    else:
        raise ValueError('LATM frame before config')
    size=0
    while True:
        n=b.read(8)
        size+=n
        if n<255:
            break
    return config, bytes(b.read(8) for _ in range(size))


def element(id_,payload):
    n=len(payload)
    for k in range(1,9):
        if n < (1<<(7*k))-1:
            return bytes.fromhex(id_)+(n|(1<<(7*k))).to_bytes(k,'big')+payload
    raise ValueError('EBML element too large')


def uint(id_,n):
    return element(id_,n.to_bytes(max(1,(n.bit_length()+7)//8),'big'))


def header(config):
    asc,core,out,channels,samples=config
    e=element
    u=uint
    ebml=e('1a45dfa3',u('4286',1)+u('42f7',1)+u('42f2',4)+u('42f3',8)
           +e('4282',b'matroska')+u('4287',4)+u('4285',2))
    info=e('1549a966',u('2ad7b1',1000000)+e('4d80',b'van HUNEN')+e('5741',b'van HUNEN'))
    af=e('b5',struct.pack('>d',core))+u('9f',channels)
    if core!=out:
        af+=e('78b5',struct.pack('>d',out))
    track=e('ae',u('d7',1)+u('73c5',1)+u('83',2)+e('86',b'A_AAC')
            +e('63a2',asc)+e('e1',af))
    return ebml+bytes.fromhex('18538067 01ffffffffffffff')+info+e('1654ae6b',track)


def main():
    old=None
    timestamp=0
    target=sys.stdout.buffer
    try:
        for frame in frames(sys.stdin.buffer):
            config,data=parse(frame,old)
            if old is None:
                target.write(header(config))
            elif config!=old:
                raise ValueError('DAB AAC config changed; select station again')
            old=config
            target.write(element('1f43b675',uint('e7',round(timestamp))+
                         element('a3',b'\x81\x00\x00\x80'+data)))
            target.flush()
            timestamp+=config[4]*1000/config[1]
    except BrokenPipeError:
        pass
    except (ValueError,IndexError) as error:
        print('DAB AAC wrapper: %s' % error,file=sys.stderr)
        sys.exit(1)


if __name__=='__main__':
    main()

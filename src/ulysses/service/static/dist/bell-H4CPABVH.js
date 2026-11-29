import{a as R,b as O,c as Ct,d as _t,e as ct,f as _,g as q,h as At,i as Ut,k as zt,o as Ft,p as dt}from"./chunk-7RABIBRU.js";import{A as Dt,B as Z,E as Vt,F as Rt,G as Ht,H as Wt,Q as gt,R as jt,S as $,X as Gt,_ as Nt,a as I,aa as nt,b as Et,ba as K,c as ut,ca as qt,d as Pt,da as J,e as Tt,ea as Q,f as x,fa as Xt,g as H,h as X,i as st,j as Bt,k as ft,l as pt,m as D,n as M,o as mt,p as Y,q as A,r as Ot,s as vt,t as E,w as It,x as P}from"./chunk-G3H7NIUS.js";var Yt=new X,at=new x,W=class extends nt{constructor(){super(),this.isLineSegmentsGeometry=!0,this.type="LineSegmentsGeometry";let t=[-1,2,0,1,2,0,-1,1,0,1,1,0,-1,0,0,1,0,0,-1,-1,0,1,-1,0],e=[-1,2,1,2,-1,1,1,1,-1,-1,1,-1,-1,-2,1,-2],i=[0,2,1,2,3,1,2,4,3,4,5,3,4,6,5,6,7,5];this.setIndex(i),this.setAttribute("position",new mt(t,3)),this.setAttribute("uv",new mt(e,2))}applyMatrix4(t){let e=this.attributes.instanceStart,i=this.attributes.instanceEnd;return e!==void 0&&(e.applyMatrix4(t),i.applyMatrix4(t),e.needsUpdate=!0),this.boundingBox!==null&&this.computeBoundingBox(),this.boundingSphere!==null&&this.computeBoundingSphere(),this}setPositions(t){let e;t instanceof Float32Array?e=t:Array.isArray(t)&&(e=new Float32Array(t));let i=new K(e,6,1);return this.setAttribute("instanceStart",new P(i,3,0)),this.setAttribute("instanceEnd",new P(i,3,3)),this.instanceCount=this.attributes.instanceStart.count,this.computeBoundingBox(),this.computeBoundingSphere(),this}setColors(t){let e;t instanceof Float32Array?e=t:Array.isArray(t)&&(e=new Float32Array(t));let i=new K(e,6,1);return this.setAttribute("instanceColorStart",new P(i,3,0)),this.setAttribute("instanceColorEnd",new P(i,3,3)),this}fromWireframeGeometry(t){return this.setPositions(t.attributes.position.array),this}fromEdgesGeometry(t){return this.setPositions(t.attributes.position.array),this}fromMesh(t){return this.fromWireframeGeometry(new Gt(t.geometry)),this}fromLineSegments(t){let e=t.geometry;return this.setPositions(e.attributes.position.array),this}computeBoundingBox(){this.boundingBox===null&&(this.boundingBox=new X);let t=this.attributes.instanceStart,e=this.attributes.instanceEnd;t!==void 0&&e!==void 0&&(this.boundingBox.setFromBufferAttribute(t),Yt.setFromBufferAttribute(e),this.boundingBox.union(Yt))}computeBoundingSphere(){this.boundingSphere===null&&(this.boundingSphere=new st),this.boundingBox===null&&this.computeBoundingBox();let t=this.attributes.instanceStart,e=this.attributes.instanceEnd;if(t!==void 0&&e!==void 0){let i=this.boundingSphere.center;this.boundingBox.getCenter(i);let s=0;for(let n=0,o=t.count;n<o;n++)at.fromBufferAttribute(t,n),s=Math.max(s,i.distanceToSquared(at)),at.fromBufferAttribute(e,n),s=Math.max(s,i.distanceToSquared(at));this.boundingSphere.radius=Math.sqrt(s),isNaN(this.boundingSphere.radius)&&console.error("THREE.LineSegmentsGeometry.computeBoundingSphere(): Computed radius is NaN. The instanced position data is likely to have NaN values.",this)}}toJSON(){}};J.line={worldUnits:{value:1},linewidth:{value:1},resolution:{value:new Tt(1,1)},dashOffset:{value:0},dashScale:{value:1},dashSize:{value:1},gapSize:{value:1}};Q.line={uniforms:vt.merge([J.common,J.fog,J.line]),vertexShader:`
		#include <common>
		#include <color_pars_vertex>
		#include <fog_pars_vertex>
		#include <logdepthbuf_pars_vertex>
		#include <clipping_planes_pars_vertex>

		uniform float linewidth;
		uniform vec2 resolution;

		attribute vec3 instanceStart;
		attribute vec3 instanceEnd;

		attribute vec3 instanceColorStart;
		attribute vec3 instanceColorEnd;

		#ifdef WORLD_UNITS

			varying vec4 worldPos;
			varying vec3 worldStart;
			varying vec3 worldEnd;

			#ifdef USE_DASH

				varying vec2 vUv;

			#endif

		#else

			varying vec2 vUv;

		#endif

		#ifdef USE_DASH

			uniform float dashScale;
			attribute float instanceDistanceStart;
			attribute float instanceDistanceEnd;
			varying float vLineDistance;

		#endif

		void trimSegment( const in vec4 start, inout vec4 end ) {

			// trim end segment so it terminates between the camera plane and the near plane

			// conservative estimate of the near plane
			float a = projectionMatrix[ 2 ][ 2 ]; // 3nd entry in 3th column
			float b = projectionMatrix[ 3 ][ 2 ]; // 3nd entry in 4th column
			float nearEstimate = - 0.5 * b / a;

			float alpha = ( nearEstimate - start.z ) / ( end.z - start.z );

			end.xyz = mix( start.xyz, end.xyz, alpha );

		}

		void main() {

			#ifdef USE_COLOR

				vColor.xyz = ( position.y < 0.5 ) ? instanceColorStart : instanceColorEnd;

			#endif

			#ifdef USE_DASH

				vLineDistance = ( position.y < 0.5 ) ? dashScale * instanceDistanceStart : dashScale * instanceDistanceEnd;
				vUv = uv;

			#endif

			float aspect = resolution.x / resolution.y;

			// camera space
			vec4 start = modelViewMatrix * vec4( instanceStart, 1.0 );
			vec4 end = modelViewMatrix * vec4( instanceEnd, 1.0 );

			#ifdef WORLD_UNITS

				worldStart = start.xyz;
				worldEnd = end.xyz;

			#else

				vUv = uv;

			#endif

			// special case for perspective projection, and segments that terminate either in, or behind, the camera plane
			// clearly the gpu firmware has a way of addressing this issue when projecting into ndc space
			// but we need to perform ndc-space calculations in the shader, so we must address this issue directly
			// perhaps there is a more elegant solution -- WestLangley

			bool perspective = ( projectionMatrix[ 2 ][ 3 ] == - 1.0 ); // 4th entry in the 3rd column

			if ( perspective ) {

				if ( start.z < 0.0 && end.z >= 0.0 ) {

					trimSegment( start, end );

				} else if ( end.z < 0.0 && start.z >= 0.0 ) {

					trimSegment( end, start );

				}

			}

			// clip space
			vec4 clipStart = projectionMatrix * start;
			vec4 clipEnd = projectionMatrix * end;

			// ndc space
			vec3 ndcStart = clipStart.xyz / clipStart.w;
			vec3 ndcEnd = clipEnd.xyz / clipEnd.w;

			// direction
			vec2 dir = ndcEnd.xy - ndcStart.xy;

			// account for clip-space aspect ratio
			dir.x *= aspect;
			dir = normalize( dir );

			#ifdef WORLD_UNITS

				vec3 worldDir = normalize( end.xyz - start.xyz );
				vec3 tmpFwd = normalize( mix( start.xyz, end.xyz, 0.5 ) );
				vec3 worldUp = normalize( cross( worldDir, tmpFwd ) );
				vec3 worldFwd = cross( worldDir, worldUp );
				worldPos = position.y < 0.5 ? start: end;

				// height offset
				float hw = linewidth * 0.5;
				worldPos.xyz += position.x < 0.0 ? hw * worldUp : - hw * worldUp;

				// don't extend the line if we're rendering dashes because we
				// won't be rendering the endcaps
				#ifndef USE_DASH

					// cap extension
					worldPos.xyz += position.y < 0.5 ? - hw * worldDir : hw * worldDir;

					// add width to the box
					worldPos.xyz += worldFwd * hw;

					// endcaps
					if ( position.y > 1.0 || position.y < 0.0 ) {

						worldPos.xyz -= worldFwd * 2.0 * hw;

					}

				#endif

				// project the worldpos
				vec4 clip = projectionMatrix * worldPos;

				// shift the depth of the projected points so the line
				// segments overlap neatly
				vec3 clipPose = ( position.y < 0.5 ) ? ndcStart : ndcEnd;
				clip.z = clipPose.z * clip.w;

			#else

				vec2 offset = vec2( dir.y, - dir.x );
				// undo aspect ratio adjustment
				dir.x /= aspect;
				offset.x /= aspect;

				// sign flip
				if ( position.x < 0.0 ) offset *= - 1.0;

				// endcaps
				if ( position.y < 0.0 ) {

					offset += - dir;

				} else if ( position.y > 1.0 ) {

					offset += dir;

				}

				// adjust for linewidth
				offset *= linewidth;

				// adjust for clip-space to screen-space conversion // maybe resolution should be based on viewport ...
				offset /= resolution.y;

				// select end
				vec4 clip = ( position.y < 0.5 ) ? clipStart : clipEnd;

				// back to clip space
				offset *= clip.w;

				clip.xy += offset;

			#endif

			gl_Position = clip;

			vec4 mvPosition = ( position.y < 0.5 ) ? start : end; // this is an approximation

			#include <logdepthbuf_vertex>
			#include <clipping_planes_vertex>
			#include <fog_vertex>

		}
		`,fragmentShader:`
		uniform vec3 diffuse;
		uniform float opacity;
		uniform float linewidth;

		#ifdef USE_DASH

			uniform float dashOffset;
			uniform float dashSize;
			uniform float gapSize;

		#endif

		varying float vLineDistance;

		#ifdef WORLD_UNITS

			varying vec4 worldPos;
			varying vec3 worldStart;
			varying vec3 worldEnd;

			#ifdef USE_DASH

				varying vec2 vUv;

			#endif

		#else

			varying vec2 vUv;

		#endif

		#include <common>
		#include <color_pars_fragment>
		#include <fog_pars_fragment>
		#include <logdepthbuf_pars_fragment>
		#include <clipping_planes_pars_fragment>

		vec2 closestLineToLine(vec3 p1, vec3 p2, vec3 p3, vec3 p4) {

			float mua;
			float mub;

			vec3 p13 = p1 - p3;
			vec3 p43 = p4 - p3;

			vec3 p21 = p2 - p1;

			float d1343 = dot( p13, p43 );
			float d4321 = dot( p43, p21 );
			float d1321 = dot( p13, p21 );
			float d4343 = dot( p43, p43 );
			float d2121 = dot( p21, p21 );

			float denom = d2121 * d4343 - d4321 * d4321;

			float numer = d1343 * d4321 - d1321 * d4343;

			mua = numer / denom;
			mua = clamp( mua, 0.0, 1.0 );
			mub = ( d1343 + d4321 * ( mua ) ) / d4343;
			mub = clamp( mub, 0.0, 1.0 );

			return vec2( mua, mub );

		}

		void main() {

			float alpha = opacity;
			vec4 diffuseColor = vec4( diffuse, alpha );

			#include <clipping_planes_fragment>

			#ifdef USE_DASH

				if ( vUv.y < - 1.0 || vUv.y > 1.0 ) discard; // discard endcaps

				if ( mod( vLineDistance + dashOffset, dashSize + gapSize ) > dashSize ) discard; // todo - FIX

			#endif

			#ifdef WORLD_UNITS

				// Find the closest points on the view ray and the line segment
				vec3 rayEnd = normalize( worldPos.xyz ) * 1e5;
				vec3 lineDir = worldEnd - worldStart;
				vec2 params = closestLineToLine( worldStart, worldEnd, vec3( 0.0, 0.0, 0.0 ), rayEnd );

				vec3 p1 = worldStart + lineDir * params.x;
				vec3 p2 = rayEnd * params.y;
				vec3 delta = p1 - p2;
				float len = length( delta );
				float norm = len / linewidth;

				#ifndef USE_DASH

					#ifdef USE_ALPHA_TO_COVERAGE

						float dnorm = fwidth( norm );
						alpha = 1.0 - smoothstep( 0.5 - dnorm, 0.5 + dnorm, norm );

					#else

						if ( norm > 0.5 ) {

							discard;

						}

					#endif

				#endif

			#else

				#ifdef USE_ALPHA_TO_COVERAGE

					// artifacts appear on some hardware if a derivative is taken within a conditional
					float a = vUv.x;
					float b = ( vUv.y > 0.0 ) ? vUv.y - 1.0 : vUv.y + 1.0;
					float len2 = a * a + b * b;
					float dlen = fwidth( len2 );

					if ( abs( vUv.y ) > 1.0 ) {

						alpha = 1.0 - smoothstep( 1.0 - dlen, 1.0 + dlen, len2 );

					}

				#else

					if ( abs( vUv.y ) > 1.0 ) {

						float a = vUv.x;
						float b = ( vUv.y > 0.0 ) ? vUv.y - 1.0 : vUv.y + 1.0;
						float len2 = a * a + b * b;

						if ( len2 > 1.0 ) discard;

					}

				#endif

			#endif

			#include <logdepthbuf_fragment>
			#include <color_fragment>

			gl_FragColor = vec4( diffuseColor.rgb, alpha );

			#include <tonemapping_fragment>
			#include <colorspace_fragment>
			#include <fog_fragment>
			#include <premultiplied_alpha_fragment>

		}
		`};var j=class extends E{constructor(t){super({type:"LineMaterial",uniforms:vt.clone(Q.line.uniforms),vertexShader:Q.line.vertexShader,fragmentShader:Q.line.fragmentShader,clipping:!0}),this.isLineMaterial=!0,this.setValues(t)}get color(){return this.uniforms.diffuse.value}set color(t){this.uniforms.diffuse.value=t}get worldUnits(){return"WORLD_UNITS"in this.defines}set worldUnits(t){t===!0?this.defines.WORLD_UNITS="":delete this.defines.WORLD_UNITS}get linewidth(){return this.uniforms.linewidth.value}set linewidth(t){this.uniforms.linewidth&&(this.uniforms.linewidth.value=t)}get dashed(){return"USE_DASH"in this.defines}set dashed(t){t===!0!==this.dashed&&(this.needsUpdate=!0),t===!0?this.defines.USE_DASH="":delete this.defines.USE_DASH}get dashScale(){return this.uniforms.dashScale.value}set dashScale(t){this.uniforms.dashScale.value=t}get dashSize(){return this.uniforms.dashSize.value}set dashSize(t){this.uniforms.dashSize.value=t}get dashOffset(){return this.uniforms.dashOffset.value}set dashOffset(t){this.uniforms.dashOffset.value=t}get gapSize(){return this.uniforms.gapSize.value}set gapSize(t){this.uniforms.gapSize.value=t}get opacity(){return this.uniforms.opacity.value}set opacity(t){this.uniforms&&(this.uniforms.opacity.value=t)}get resolution(){return this.uniforms.resolution.value}set resolution(t){this.uniforms.resolution.value.copy(t)}get alphaToCoverage(){return"USE_ALPHA_TO_COVERAGE"in this.defines}set alphaToCoverage(t){this.defines&&(t===!0!==this.alphaToCoverage&&(this.needsUpdate=!0),t===!0?this.defines.USE_ALPHA_TO_COVERAGE="":delete this.defines.USE_ALPHA_TO_COVERAGE)}};var wt=new H,Zt=new x,$t=new x,k=new H,L=new H,U=new H,yt=new x,bt=new Bt,C=new qt,Kt=new x,rt=new X,ot=new st,z=new H,F,V;function Jt(u,t,e){return z.set(0,0,-t,1).applyMatrix4(u.projectionMatrix),z.multiplyScalar(1/z.w),z.x=V/e.width,z.y=V/e.height,z.applyMatrix4(u.projectionMatrixInverse),z.multiplyScalar(1/z.w),Math.abs(Math.max(z.x,z.y))}function se(u,t){let e=u.matrixWorld,i=u.geometry,s=i.attributes.instanceStart,n=i.attributes.instanceEnd,o=Math.min(i.instanceCount,s.count);for(let a=0,r=o;a<r;a++){C.start.fromBufferAttribute(s,a),C.end.fromBufferAttribute(n,a),C.applyMatrix4(e);let c=new x,l=new x;F.distanceSqToSegment(C.start,C.end,l,c),l.distanceTo(c)<V*.5&&t.push({point:l,pointOnLine:c,distance:F.origin.distanceTo(l),object:u,face:null,faceIndex:a,uv:null,uv1:null})}}function ne(u,t,e){let i=t.projectionMatrix,n=u.material.resolution,o=u.matrixWorld,a=u.geometry,r=a.attributes.instanceStart,c=a.attributes.instanceEnd,l=Math.min(a.instanceCount,r.count),d=-t.near;F.at(1,U),U.w=1,U.applyMatrix4(t.matrixWorldInverse),U.applyMatrix4(i),U.multiplyScalar(1/U.w),U.x*=n.x/2,U.y*=n.y/2,U.z=0,yt.copy(U),bt.multiplyMatrices(t.matrixWorldInverse,o);for(let h=0,f=l;h<f;h++){if(k.fromBufferAttribute(r,h),L.fromBufferAttribute(c,h),k.w=1,L.w=1,k.applyMatrix4(bt),L.applyMatrix4(bt),k.z>d&&L.z>d)continue;if(k.z>d){let m=k.z-L.z,b=(k.z-d)/m;k.lerp(L,b)}else if(L.z>d){let m=L.z-k.z,b=(L.z-d)/m;L.lerp(k,b)}k.applyMatrix4(i),L.applyMatrix4(i),k.multiplyScalar(1/k.w),L.multiplyScalar(1/L.w),k.x*=n.x/2,k.y*=n.y/2,L.x*=n.x/2,L.y*=n.y/2,C.start.copy(k),C.start.z=0,C.end.copy(L),C.end.z=0;let v=C.closestPointToPointParameter(yt,!0);C.at(v,Kt);let w=Pt.lerp(k.z,L.z,v),p=w>=-1&&w<=1,y=yt.distanceTo(Kt)<V*.5;if(p&&y){C.start.fromBufferAttribute(r,h),C.end.fromBufferAttribute(c,h),C.start.applyMatrix4(o),C.end.applyMatrix4(o);let m=new x,b=new x;F.distanceSqToSegment(C.start,C.end,b,m),e.push({point:b,pointOnLine:m,distance:F.origin.distanceTo(b),object:u,face:null,faceIndex:h,uv:null,uv1:null})}}}var lt=class extends A{constructor(t=new W,e=new j({color:Math.random()*16777215})){super(t,e),this.isLineSegments2=!0,this.type="LineSegments2"}computeLineDistances(){let t=this.geometry,e=t.attributes.instanceStart,i=t.attributes.instanceEnd,s=new Float32Array(2*e.count);for(let o=0,a=0,r=e.count;o<r;o++,a+=2)Zt.fromBufferAttribute(e,o),$t.fromBufferAttribute(i,o),s[a]=a===0?0:s[a-1],s[a+1]=s[a]+Zt.distanceTo($t);let n=new K(s,2,1);return t.setAttribute("instanceDistanceStart",new P(n,1,0)),t.setAttribute("instanceDistanceEnd",new P(n,1,1)),this}raycast(t,e){let i=this.material.worldUnits,s=t.camera;s===null&&!i&&console.error('LineSegments2: "Raycaster.camera" needs to be set in order to raycast against LineSegments2 while worldUnits is set to false.');let n=t.params.Line2!==void 0&&t.params.Line2.threshold||0;F=t.ray;let o=this.matrixWorld,a=this.geometry,r=this.material;V=r.linewidth+n,a.boundingSphere===null&&a.computeBoundingSphere(),ot.copy(a.boundingSphere).applyMatrix4(o);let c;if(i)c=V*.5;else{let d=Math.max(s.near,ot.distanceToPoint(F.origin));c=Jt(s,d,r.resolution)}if(ot.radius+=c,F.intersectsSphere(ot)===!1)return;a.boundingBox===null&&a.computeBoundingBox(),rt.copy(a.boundingBox).applyMatrix4(o);let l;if(i)l=V*.5;else{let d=Math.max(s.near,rt.distanceToPoint(F.origin));l=Jt(s,d,r.resolution)}rt.expandByScalar(l),F.intersectsBox(rt)!==!1&&(i?se(this,e):ne(this,s,e))}onBeforeRender(t){let e=this.material.uniforms;e&&e.resolution&&(t.getViewport(wt),this.material.uniforms.resolution.value.set(wt.z,wt.w))}};var Mt=Math.PI*2,et=Math.PI/180,xt={az:-22*et,el:14*et},tt={az:0,el:0},ae=["paper","sheet","enamel","enamel-in","ink","graphite","rule","hairline","contract","flagsmith","win","loss","amber"];function Qt(){let u=getComputedStyle(document.documentElement),t={};for(let e of ae)t[e]=new pt(u.getPropertyValue("--"+e).trim()||"#000");return t}var re=u=>u<.5?4*u*u*u:1-Math.pow(-2*u+2,3)/2,G=u=>1-Math.pow(1-u,3),St=u=>Math.max(0,Math.min(1,u)),T=(u,t,e)=>u+(t-u)*e;function oe(u=72,t=8){let e=new nt,i=[],s=[],n=[];for(let o=0;o<=u;o++)for(let a=0;a<=t;a++)i.push(o/u*Mt),s.push(a/t*Mt);for(let o=0;o<u;o++)for(let a=0;a<t;a++){let r=o*(t+1)+a,c=(o+1)*(t+1)+a;n.push(r,c,r+1,c,c+1,r+1)}return e.setIndex(n),e.setAttribute("position",new M(new Float32Array(i.length*3),3)),e.setAttribute("aU",new M(new Float32Array(i),1)),e.setAttribute("aV",new M(new Float32Array(s),1)),e}var le=`
attribute float aU; attribute float aV;
attribute float aX; attribute float aRadius; attribute float aState; attribute float aHighlight;
attribute float aOpen; attribute float aSide; attribute float aTube; attribute float aFade; attribute float aDim;
uniform vec3 uCol[9]; uniform vec3 uHair; uniform vec3 uSheet;
varying float vU; varying float vState; varying float vOpen; varying float vSide; varying vec3 vColor; varying vec3 vN;
varying float vFade;
void main() {
  vFade = aFade;
  float t = aTube * (1.0 + 0.8 * aHighlight);
  vec3 radial = vec3(0.0, sin(aU), cos(aU));
  vec3 n = radial * cos(aV) + vec3(sin(aV), 0.0, 0.0);
  vec3 p = vec3(aX, 0.0, 0.0) + radial * aRadius + n * t;
  int s = int(aState + 0.5);
  vec3 c = uCol[0];
  for (int i = 0; i < 9; i++) { if (i == s) c = uCol[i]; }
  c = mix(uHair, c, aFade);
  c = mix(uSheet, c, aDim);
  vColor = c; vU = aU; vState = aState; vOpen = aOpen; vSide = aSide; vN = n;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
}`,he=`
uniform vec3 uLight; uniform float uHide;
varying float vU; varying float vState; varying float vOpen; varying float vSide; varying vec3 vColor; varying vec3 vN;
varying float vFade;
void main() {
  if (uHide > 0.5 && vFade < 0.02) discard;
  float s = floor(vState + 0.5);
  if (abs(s - 6.0) < 0.5 && fract(vU * 16.0 / 6.2831853) > 0.55) discard;
  if (abs(s - 7.0) < 0.5 && fract(vU * 40.0 / 6.2831853) > 0.42) discard;
  if (abs(s - 8.0) < 0.5 && fract(vU * 24.0 / 6.2831853) > 0.7) discard;
  if (vOpen > 0.001) {
    float c = vSide > 0.0 ? 1.5707963 : -1.5707963;
    float d = abs(atan(sin(vU - c), cos(vU - c)));
    if (d < vOpen * 0.8726646) discard;
  }
  float l = 0.80 + 0.20 * max(dot(normalize(vN), uLight), 0.0);
  gl_FragColor = vec4(vColor * l, 1.0);
  #include <colorspace_fragment>
}`,ce=`
varying vec3 vP; varying vec3 vNrm; varying vec2 vUv;
void main() { vP = position; vNrm = normal; vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,de=`
uniform vec3 uOut; uniform vec3 uIn; uniform vec3 uLine; uniform vec3 uSky; uniform vec3 uGround; uniform vec3 uTintCol;
uniform float uCast; uniform float uTint; uniform float uLooks; uniform vec3 uL; uniform float uDim;
varying vec3 vP; varying vec3 vNrm; varying vec2 vUv;
void main() {
  if (vUv.x > uCast) discard;
  vec3 n = normalize(vNrm) * (gl_FrontFacing ? 1.0 : -1.0);
  vec3 base = gl_FrontFacing ? uIn : uOut;
  float amb = mix(0.95, 1.05, 0.5 + 0.5 * n.y);
  float dif = max(dot(n, uL), 0.0) * 0.16;
  vec3 col = base * (amb * 0.94 + dif);
  float f = (vP.x + 4.0) / 8.0 * uLooks;
  float wf = max(fwidth(f), 1e-4);
  float a1 = 1.0 - smoothstep(0.35, 1.1, abs(f - floor(f + 0.5)) / wf);
  float g = vUv.y * 12.0;
  float wg = max(fwidth(g), 1e-4);
  float a2 = 1.0 - smoothstep(0.35, 1.1, abs(g - floor(g + 0.5)) / wg);
  col = mix(col, uLine, 0.28 * max(a1, a2));
  float edge = 1.0 - smoothstep(0.0, 0.012, uCast - vUv.x);
  col = mix(col, uLine, edge * step(uCast, 0.999) * 0.8);
  col = mix(col, uTintCol, 0.08 * uTint);
  gl_FragColor = vec4(col, uDim);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
}`;function te(u,t=48){let e=u.length,i=new Float32Array(e*(t+1)*3),s=new Float32Array(e*(t+1)*3),n=new Float32Array(e*(t+1)*2),o=0,a=0;for(let l=0;l<e;l++){let[d,h]=u[l],f=Math.max(0,l-1),g=Math.min(e-1,l+1),v=(u[g][1]-u[f][1])/(u[g][0]-u[f][0]||1);for(let w=0;w<=t;w++){let p=w/t*Math.PI,y=Math.cos(p),m=-Math.sin(p);i[o]=d,i[o+1]=h*y,i[o+2]=h*m;let b=Math.hypot(v,1);s[o]=-v/b,s[o+1]=y/b,s[o+2]=m/b,o+=3,n[a++]=e>1?l/(e-1):0,n[a++]=w/t}}let r=[];for(let l=0;l<e-1;l++)for(let d=0;d<t;d++){let h=l*(t+1)+d,f=(l+1)*(t+1)+d;r.push(h,h+1,f,f,h+1,f+1)}let c=new Y;return c.setAttribute("position",new M(i,3)),c.setAttribute("normal",new M(s,3)),c.setAttribute("uv",new M(n,2)),c.setIndex(r),c}function N(u,t,e,i={}){let s=new W;s.setPositions(u.length?u:[0,0,0,0,0,0]);let n=new j({color:t,linewidth:e,toneMapped:!1,dashed:!!i.dashed,dashSize:i.dash||.12,gapSize:i.gap||.08,transparent:!!i.transparent,opacity:i.opacity??1,depthTest:i.depthTest??!0}),o=new lt(s,n);return i.dashed&&o.computeLineDistances(),u.length||(o.visible=!1),o}function ue(){let u=document.createElement("canvas");u.width=256,u.height=64;let t=u.getContext("2d"),e=t.createRadialGradient(128,32,2,128,32,128);e.addColorStop(0,"rgba(0,0,0,1)"),e.addColorStop(1,"rgba(0,0,0,0)"),t.setTransform(1,0,0,.25,0,24),t.fillStyle=e,t.fillRect(0,0,256,256);let i=new Ht(u);return i.colorSpace=ut,i}var kt=class{constructor(t,e){this.plate=t,this.opts=e,this.scene=t.scene,this.stage=t.stage,this.e=At(this.scene),this.tok=Qt(),this.tweens=[],this.running=!1,this.visible=!1,this.started=!1,this.frames=0,this.frameTimes=[],this.lost=0,this.slow=!1,this.highlighted={seq:null,k:null};let i=document.createElement("canvas");i.setAttribute("aria-hidden","true"),this.canvas=i,this.renderer=new Xt({canvas:i,antialias:devicePixelRatio<2,powerPreference:"low-power",alpha:!1}),this.renderer.outputColorSpace=ut,this.renderer.toneMapping=Et,this.world=new It,this.camera=new Nt(-1,1,1,-1,.1,100),this.view={...e.phone||e.reduced||this.scene.kind==="calibration"?tt:xt},this.orbitVel={az:0,el:0},this.build(),this.stage.insertBefore(i,this.stage.firstChild),this.resize(),new ResizeObserver(()=>{this.resize(),this.invalidate()}).observe(this.stage),this.bindVisibility(),this.bindPointer(),this.bindTheme(),i.addEventListener("webglcontextlost",s=>this.onLost(s)),i.addEventListener("webglcontextrestored",()=>this.onRestored()),e.debug&&(this.debugEl=this.makeDebug())}maybeStart(){this.started||!this.visible||(this.started=!0,this.intro())}build(){let t=this.tok,e=this.e,i=this.scene,s=this.world;s.background=t.sheet.clone();let n=this.mats={},o=new Wt(.016,.016,8.4,8,1,!0);o.rotateZ(Math.PI/2),n.ink=new D({color:t.ink,toneMapped:!1}),s.add(new A(o,n.ink));let a=i.planned||[];if(a.length){let p=new Z(new Ot(.006,.08,.006),n.ink,a.length),y=new ft;a.forEach((m,b)=>{y.position.set(q(m.t),0,0),y.updateMatrix(),p.setMatrixAt(b,y.matrix)}),s.add(p)}let r=[...e.rings.map(p=>({...p})),...e.proposed.map((p,y)=>({k:-(y+1),x:p.x,r:p.r,state:8,open:0,side:0}))];this.ringList=r;let c=Math.max(r.length,1),l=oe(),d=(p,y)=>{let m=new Dt(new Float32Array(c),1);return m.setUsage(35048),r.forEach((b,S)=>m.array[S]=y(b,S)),l.setAttribute(p,m),m},h=this.dimFrom();this.ra={x:d("aX",p=>p.x),radius:d("aRadius",p=>p.r),state:d("aState",p=>p.state),hi:d("aHighlight",()=>0),open:d("aOpen",p=>p.open),side:d("aSide",p=>p.side),tube:d("aTube",p=>this.tubeFor(p.state)),fade:d("aFade",()=>1),dim:d("aDim",p=>h!==null&&p.k>h?.3:1)},l.instanceCount=r.length,n.ring=new E({vertexShader:le,fragmentShader:he,toneMapped:!1,uniforms:{uCol:{value:this.ringColors()},uHair:{value:t.hairline},uSheet:{value:t.sheet},uHide:{value:0},uLight:{value:new x(-.35,.6,.72).normalize()}}}),this.rings=new A(l,n.ring),this.rings.frustumCulled=!1,r.length&&s.add(this.rings);let f=e.profile,g=f.length>1&&(!i.wire||i.kind==="sign");if(n.shell=new E({vertexShader:ce,fragmentShader:de,side:I,transparent:!1,polygonOffset:!0,polygonOffsetFactor:1,polygonOffsetUnits:2,uniforms:{uOut:{value:t.enamel},uIn:{value:t["enamel-in"]},uLine:{value:t.contract},uSky:{value:new pt("#ffffff")},uGround:{value:t["enamel-in"]},uTintCol:{value:t.ink},uCast:{value:i.signed?1:0},uTint:{value:0},uLooks:{value:Math.max(a.length,1)},uL:{value:new x(-3,5,4).normalize()},uDim:{value:1}}}),g&&(this.shell=new A(te(f),n.shell),s.add(this.shell)),f.length>1){let p=[];for(let y of[1,-1])for(let m=0;m<f.length-1;m++)p.push(f[m][0],y*f[m][1],0,f[m+1][0],y*f[m+1][1],0);this.edge=N(p,this.pencil?t.graphite:t.contract,2),s.add(this.edge)}let v=e.banner;n.banner=new D({color:t.flagsmith,transparent:!0,opacity:.07,depthWrite:!1,side:I,toneMapped:!1}),i.kind;{let p=te([[-4,v],[4,v]],32);s.add(new A(p,n.banner)),this.bannerLines=N([-4,v,0,4,v,0,-4,-v,0,4,-v,0],t.flagsmith,1.5,{dashed:!0}),s.add(this.bannerLines)}this.buildThread(),n.shadow=new D({map:ue(),transparent:!0,opacity:.1,depthWrite:!1,toneMapped:!1,color:t.ink});let w=new A(new jt(9.6,2.6),n.shadow);if(w.rotation.x=-Math.PI/2,w.position.y=-R*O-.25,s.add(w),i.end_cap){let p=[...e.rings].reverse().find(y=>y.state!==_.GHOST);if(p){let y=new A(new $(0,p.r,64),new E({transparent:!0,depthWrite:!1,side:I,toneMapped:!1,uniforms:{uInk:{value:t.ink}},vertexShader:"varying vec3 vP; void main(){ vP = position; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.0);}",fragmentShader:`uniform vec3 uInk; varying vec3 vP; void main(){ float s = fract((vP.x + vP.y) * 9.0); if (s > 0.18) discard; gl_FragColor = vec4(uInk, 0.35); 
#include <colorspace_fragment>
}`}));y.rotation.y=Math.PI/2,y.position.x=p.x,s.add(y)}}i.paths&&i.paths.length&&this.buildFan(),i.action_now&&(this.nowLine=N([3.4,-R*O,0,3.4,R*O,0],t.amber,2),s.add(this.nowLine))}tubeFor(t){return{3:.034,4:.034,2:.026,5:.028,7:.012,8:.016}[t]??.02}get pencil(){return!this.scene.signed&&(this.scene.kind==="sign"||this.scene.kind==="example")}ringColors(){let t=this.tok,e=this.pencil?t.graphite:t.contract;return[e,e,e,t.win,t.loss,t.graphite,e,t.rule,t.amber]}dimFrom(){if(!this.scene.dim_after)return null;let t=0;for(let e of this.scene.history||[])e.counted&&e.look_number&&(t=e.look_number);return t}buildThread(){let t=this.tok,e=this.e,i=this.scene,s=this.world,n=[];for(let c of e.thread)for(let l=0;l<c.length-1;l++)n.push(c[l][0],c[l][1],0,c[l+1][0],c[l+1][1],0);this.threadFull=new Float32Array(n),this.threadSegs=n.length/6,this.thread=N(n,t.ink,2.5),s.add(this.thread);let o=e.beads.filter(c=>c.kind==="bead"),a=e.beads.filter(c=>c.kind==="hollow"||c.kind==="current-hollow"||c.kind==="tick");this.beadList=o,this.beads=new Z(new gt(.05,1),this.mats.ink,Math.max(o.length,1)),this.beads.count=o.length,this.beads.frustumCulled=!1,s.add(this.beads),this.hollowList=a,this.mats.hollow=new D({color:t.ink,toneMapped:!1,side:I}),this.hollow=new Z(new $(.055,.075,28),this.mats.hollow,Math.max(a.length,1)),this.hollow.count=a.length,this.hollow.frustumCulled=!1,s.add(this.hollow),this.sirenList=e.beads.filter(c=>c.siren),this.mats.siren=new D({color:t.flagsmith,toneMapped:!1,side:I}),this.sirens=new Z(new $(.15,.185,4,1),this.mats.siren,Math.max(this.sirenList.length,1)),this.sirens.count=0,this.sirens.frustumCulled=!1,s.add(this.sirens),this.seqProgress=new Map;{let c=0,l=-1;for(let d of i.history||[]){if(d.z===null||d.z===void 0){l>=0&&(c+=l),l=-1;continue}l+=1,this.seqProgress.set(d.seq,c+l)}}let r=e.beads.find(c=>c.kind==="current");if(this.current=r||null,r){this.curBead=new A(new gt(.08,2),this.mats.ink),this.halo=new A(new $(.11,.125,40),this.mats.hollow),this.needle=N([r.x,0,0,r.x,r.y,0],t.ink,1.25),s.add(this.curBead,this.halo,this.needle),this.needleY=r.y,this.needleV=0;let c=i.decision,l=e.rings.find(d=>d.k===c?.look_number&&d.state!==_.GHOST);if(c&&c.outcome==="hold"&&l){let d=r.y>=0?l.r:-l.r,h=l.x+.2;this.dim=N([h,r.y,0,h,d,0,l.x+.1,d,0,h+.1,d,0,r.x+.1,r.y,0,h+.1,r.y,0],t.ink,1);let f=Math.sign(d-r.y)||1,g=.06,v=new Float32Array([h,d,0,h-g*.45,d-f*g,0,h+g*.45,d-f*g,0,h,r.y,0,h+g*.45,r.y+f*g,0,h-g*.45,r.y+f*g,0]),w=new Y;w.setAttribute("position",new M(v,3)),this.arrows=new A(w,new D({color:t.ink,toneMapped:!1,side:I,transparent:!0})),s.add(this.dim,this.arrows)}}this.placeBeads(this.threadSegs)}buildFan(){let t=this.tok,e=this.scene,i=e.paths,s=i.length,n=e.looks,o=[],a=[],r=[],c=[],l=[],d=[],h=[],f=[],g=[],v=[];i.forEach((S,ee)=>{let ht=(ee+.5)/s*Math.PI,ie=S.contract?2:S.banner?1:0,it=S.points.filter(B=>B[1]!==null);for(let B=0;B<it.length-1;B++)for(let Lt of[it[B],it[B+1]])o.push(q(Lt[0]/n),0,0),a.push(Math.max(-O,Math.min(O,Lt[1]))),r.push(ht),c.push(ie),l.push(it[B+1][0]);S.banner&&(d.push(q(S.banner.look/n),0,0),h.push(S.banner.z),f.push(ht),g.push(0),v.push(S.banner.look)),S.contract&&(d.push(q(S.contract.look/n),0,0),h.push(S.contract.z),f.push(ht),g.push(1),v.push(S.contract.look))});let w=new Y;w.setAttribute("position",new M(new Float32Array(o),3)),w.setAttribute("aZ",new M(new Float32Array(a),1)),w.setAttribute("aPhi",new M(new Float32Array(r),1)),w.setAttribute("aCat",new M(new Float32Array(c),1)),w.setAttribute("aLook",new M(new Float32Array(l),1));let p=s>500?.06:.22,y=s>500?.3:.6;this.fanU={uFan:{value:this.view.az===0?0:1},uLook:{value:n},uK:{value:R},uFilter:{value:0},uInk:{value:t.ink},uFlag:{value:t.flagsmith},uCon:{value:t.contract},uA:{value:new x(p,y,.9)}};let m=`
      attribute float aZ; attribute float aPhi; attribute float aCat; attribute float aLook;
      uniform float uFan; uniform float uLook; uniform float uK; uniform float uFilter;
      uniform vec3 uInk; uniform vec3 uFlag; uniform vec3 uCon; uniform vec3 uA;
      varying vec4 vC;
      void main() {
        float ph = mix(1.5707963, aPhi, uFan);
        vec3 d = vec3(0.0, sin(ph), -cos(ph));
        vec3 p = vec3(position.x, 0.0, 0.0) + d * uK * aZ;
        vec3 c = aCat > 1.5 ? uCon : (aCat > 0.5 ? uFlag : uInk);
        float a = aCat > 1.5 ? uA.z : (aCat > 0.5 ? uA.y : uA.x);
        if (uFilter > 0.5 && uFilter < 1.5 && aCat < 0.5) a = 0.03;
        if (uFilter > 1.5 && aCat < 1.5) a = 0.03;
        if (aLook > uLook + 0.01) a = 0.0;
        vC = vec4(c, a);
        gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
      }`;this.fan=new Vt(w,new E({vertexShader:m,transparent:!0,depthWrite:!1,toneMapped:!1,uniforms:this.fanU,fragmentShader:`varying vec4 vC; void main(){ if (vC.a <= 0.0) discard; gl_FragColor = vC; 
#include <colorspace_fragment>
}`})),this.fan.frustumCulled=!1,this.world.add(this.fan);let b=new Y;b.setAttribute("position",new M(new Float32Array(d),3)),b.setAttribute("aZ",new M(new Float32Array(h),1)),b.setAttribute("aPhi",new M(new Float32Array(f),1)),b.setAttribute("aType",new M(new Float32Array(g),1)),b.setAttribute("aLook",new M(new Float32Array(v),1)),this.points=new Rt(b,new E({transparent:!0,depthTest:!1,toneMapped:!1,uniforms:{...this.fanU,uPx:{value:6*Math.min(devicePixelRatio,1.75)},uSheet:{value:t.sheet}},vertexShader:`
        attribute float aZ; attribute float aPhi; attribute float aType; attribute float aLook;
        uniform float uFan; uniform float uLook; uniform float uK; uniform float uFilter; uniform float uPx;
        uniform vec3 uFlag; uniform vec3 uCon; varying vec4 vC;
        void main() {
          float ph = mix(1.5707963, aPhi, uFan);
          vec3 p = vec3(position.x, 0.0, 0.0) + vec3(0.0, sin(ph), -cos(ph)) * uK * aZ;
          float a = aLook > uLook + 0.01 ? 0.0 : 1.0;
          if (uFilter > 1.5 && aType < 0.5) a *= 0.15;
          if (uFilter > 0.5 && uFilter < 1.5 && aType > 0.5) a *= 0.15;
          vC = vec4(aType > 0.5 ? uCon : uFlag, a);
          gl_PointSize = uPx;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
        }`,fragmentShader:`uniform vec3 uSheet; varying vec4 vC; void main(){ vec2 q = gl_PointCoord - 0.5; float r = length(q); if (r > 0.5 || vC.a <= 0.0) discard; vec3 c = r > 0.36 ? uSheet : vC.rgb; gl_FragColor = vec4(c, vC.a); 
#include <colorspace_fragment>
}`})),this.points.frustumCulled=!1,this.points.renderOrder=5,this.world.add(this.points)}placeBeads(t){let e=this.e,i=this.threadSegs,s=this.threadFull,n=this.thread.geometry;if(i>0){let h=Math.floor(t),f=t-h,g=n.attributes.instanceStart.data.array;if(g.set(s),h<i&&f>0){let v=h*6;g[v+3]=T(s[v],s[v+3],f),g[v+4]=T(s[v+1],s[v+4],f)}n.attributes.instanceStart.data.needsUpdate=!0,n.instanceCount=Math.min(i,h+(f>0?1:0)),this.thread.visible=n.instanceCount>0}let o=i>0?(()=>{let f=Math.min(i-1,Math.floor(t))*6;return t>=i?1/0:T(s[f],s[f+3],t-Math.floor(t))+1e-6})():1/0,a=this.tourX??1/0,r=new ft,c=this.camera.quaternion,l=0;for(let h of this.beadList){if(h.x>o+1e-6||h.x>a+1e-6)break;r.position.set(h.x,h.y,0),r.quaternion.identity(),r.scale.setScalar(this.highlighted.seq===h.seq?1.9:1),r.updateMatrix(),this.beads.setMatrixAt(l++,r.matrix)}this.beads.count=l,this.beads.instanceMatrix.needsUpdate=!0,l=0;for(let h of this.hollowList)h.x>o+1e-6&&h.kind!=="tick"||h.x>a+1e-6||(r.position.set(h.x,h.y,.001),r.quaternion.copy(c),r.scale.setScalar((h.kind==="tick",1*(this.highlighted.seq===h.seq?1.7:1))),r.updateMatrix(),this.hollow.setMatrixAt(l++,r.matrix));this.hollow.count=l,this.hollow.instanceMatrix.needsUpdate=!0,l=0;for(let h of this.sirenList)h.x>o+1e-6||h.x>a+1e-6||(r.position.set(h.x,h.y,.003),r.quaternion.copy(c),r.scale.setScalar(1),r.updateMatrix(),this.sirens.setMatrixAt(l++,r.matrix));this.sirens.count=l,this.sirens.instanceMatrix.needsUpdate=!0;let d=t>=i&&(!this.current||this.current.x<=a+1e-6);if(this.current){let h=this.needleY;this.curBead.position.set(this.current.x,h,0),this.halo.position.set(this.current.x,h,.002),this.halo.quaternion.copy(c),this.curBead.visible=this.halo.visible=this.needle.visible=d;let f=this.needle.geometry.attributes.instanceStart.data.array;f[4]=h,this.needle.geometry.attributes.instanceStart.data.needsUpdate=!0}}resize(){let t=Math.max(1,this.stage.clientWidth),e=Math.max(1,this.stage.clientHeight),i=Math.min(devicePixelRatio||1,1.75);if((t*e*i*i>12e5||innerWidth<640)&&(i=Math.min(i,1.25)),!(t===this.w&&e===this.h&&i===this.dpr)){this.dpr=i,this.renderer.setPixelRatio(i),this.renderer.setSize(t,e,!1),this.w=t,this.h=e;for(let s of[this.edge,this.bannerLines,this.thread,this.needle,this.dim,this.nowLine])s&&s.material.resolution.set(t,e);this.placeCamera(),this.started&&!this.lost&&(this.renderer.render(this.world,this.camera),this.plate.chips.place(s=>this.project(s),this.w,this.h))}}placeCamera(){let{az:t,el:e}=this.view,i=new x(Math.sin(t)*Math.cos(e),Math.sin(e),Math.cos(t)*Math.cos(e)),s=this.camera;s.position.copy(i).multiplyScalar(30),s.up.set(0,1,0),s.lookAt(0,0,0),s.updateMatrixWorld();let n=new x().setFromMatrixColumn(s.matrixWorld,0),o=new x().setFromMatrixColumn(s.matrixWorld,1),a=Ct/2,r=_t/2,c=R*O,l=0,d=0;for(let f of[-1,1])for(let g of[-1,1])for(let v of[-1,1]){let w=new x(f*a,g*r,v*(t===0&&e===0?0:c));l=Math.max(l,Math.abs(w.dot(n))),d=Math.max(d,Math.abs(w.dot(o)))}let h=Ut(this.w/this.h,2*l*(1+ct),2*d*(1+ct));s.left=-h.halfW,s.right=h.halfW,s.top=h.halfH,s.bottom=-h.halfH,s.near=.1,s.far=100,s.updateProjectionMatrix()}project(t){let e=new x(t[0],t[1],t[2]||0).project(this.camera);return[(e.x*.5+.5)*this.w,(-e.y*.5+.5)*this.h]}setView(t){let e=t==="read"?tt:xt,i={...this.view},s=this.fanU?this.fanU.uFan.value:0,n=t==="read"?0:1;this.tween(this.opts.reduced?0:500,o=>{let a=re(o);this.view.az=T(i.az,e.az,a),this.view.el=T(i.el,e.el,a),this.fanU&&(this.fanU.uFan.value=T(s,n,a)),o>=1&&(this.view.az=e.az,this.view.el=e.el),this.placeCamera()},"view")}tween(t,e,i){return i&&(this.tweens=this.tweens.filter(s=>s.key!==i)),new Promise(s=>{if(t<=0){e(1),s(),this.invalidate();return}this.tweens.push({start:performance.now(),ms:t,fn:e,resolve:s,key:i}),this.invalidate()})}intro(){if(this.opts.tour&&this.plate.tour){this.introDone=!1,this.view={...tt},this.placeCamera(),this.plate.tour.play();return}let t=this.scene,e=this.ra,i=this.threadSegs,s=()=>this.labels(!0);if(this.opts.reduced||this.scene.kind==="calibration"){this.progress=i,this.placeBeads(i),s(),this.introDone=!0,this.ready();return}this.labels(!1);let o=this.ringList.length,a=Math.min(16,480/Math.max(o,1)),c=(t.history||[]).filter(m=>m.z!==null&&m.z!==void 0).length>10?40:120,l=this.opts.arrived,d=l?Math.max(0,i-1):0;for(let m=0;m<o;m++)e.fade.array[m]=l?1:0;e.fade.needsUpdate=!0;let h=t.signed&&!t.wire?1:0;this.mats.shell.uniforms.uCast.value=l?h:0,this.needleY=0,this.progress=d,this.placeBeads(d),this.ready();let f=l?0:900,g=l?600:c*Math.max(i,0),v=[];l||(v.push(this.tween(640,m=>{let b=m*640;for(let S=0;S<o;S++)e.fade.array[S]=St((b-S*a)/160);e.fade.needsUpdate=!0},"lash")),h&&v.push(this.delay(300).then(()=>this.tween(900,m=>{this.mats.shell.uniforms.uCast.value=G(m)},"cast")))),this.introDone=!1;let p=this.delay(f).then(()=>this.tween(g,m=>{this.progress=T(d,i,l?G(m):m),this.placeBeads(this.progress)},"thread")).then(()=>(this.springing=!!this.current,this.needleV=0,this.invalidate(),this.delay(600))).then(()=>{s(),this.introDone=!0,!this.opts.phone&&this.plate.wantsView==="inspect"&&this.setView("inspect")});this.view={...tt},this.placeCamera();let y=()=>this.skipIntro();for(let m of["keydown","pointerdown","wheel"])addEventListener(m,y,{once:!0,passive:!0});this.introPromise=Promise.all([...v,p])}skipIntro(){if(this.started||(this.started=!0,this.intro()),this.introDone)return;this.introDone=!0;for(let e of this.tweens)e.fn(1),e.resolve();this.tweens=[];let t=this.ra;for(let e=0;e<t.fade.array.length;e++)t.fade.array[e]=1;t.fade.needsUpdate=!0,this.mats.shell.uniforms.uCast.value=this.scene.signed&&!this.scene.wire?1:0,this.progress=this.threadSegs,this.springing=!1,this.current&&(this.needleY=this.current.y),this.placeBeads(this.progress),this.labels(!0),!this.opts.phone&&this.plate.wantsView==="inspect"&&(this.view={...xt},this.placeCamera()),this.invalidate()}delay(t){return new Promise(e=>setTimeout(e,t))}tourReset(){this.started=!0;for(let e of this.tweens)e.resolve();this.tweens=[],this.introDone=!1;let t=this.ra;for(let e=0;e<t.fade.array.length;e++)t.fade.array[e]=0;t.fade.needsUpdate=!0,this.mats.ring.uniforms.uHide.value=1,this.tourX=-1/0,this.mats.shell.uniforms.uCast.value=0,this.shell&&(this.shell.visible=!1),this.edge&&(this.edge.visible=!1),this.mats.banner.opacity=0,this.bannerLines&&(this.bannerLines.visible=!1),this.dim&&(this.dim.visible=this.arrows.visible=!1),this.springing=!1,this.needleY=this.current?this.current.y:0,this.progress=0,this.placeBeads(0),this.labels(!1),this.view={...tt},this.placeCamera(),this.invalidate()}tourRings(t,e){let i=this.ra,s=this.ringList.map((a,r)=>[a,r]).filter(([a,r])=>i.fade.array[r]<1&&(a.k<0||a.k<=t)).map(([,a])=>a),n=s.length?e/s.length:0;return this.tween(e+160,a=>{let r=a*(e+160);s.forEach((c,l)=>{i.fade.array[c]=St((r-l*n)/160)}),i.fade.needsUpdate=!0},"tour-rings").then(()=>{if(this.ringList.every((a,r)=>i.fade.array[r]>=1)){this.shell&&(this.shell.visible=!0),this.edge&&(this.edge.visible=!0);let a=this.scene.signed&&!this.scene.wire?1:0;return this.tween(e?600:0,r=>{this.mats.shell.uniforms.uCast.value=a*G(r)},"cast")}})}tourBanner(t){return this.bannerLines&&(this.bannerLines.visible=!0),this.tween(t,e=>{this.mats.banner.opacity=.07*e},"tour-banner")}tourDrawTo(t,e){let i=this.seqProgress.get(t);if(i===void 0)return Promise.resolve();let s=this.progress??0,n=i>=this.threadSegs?this.threadSegs:i,o=this.e.beads.find(a=>a.seq===t);return o&&(this.tourX=o.x),this.tween(e,a=>{this.progress=T(s,n,G(a)),this.placeBeads(this.progress)},"thread")}tourFinish(){for(let t of this.tweens)t.resolve();this.tweens=[],this.shell&&(this.shell.visible=!0),this.edge&&(this.edge.visible=!0),this.bannerLines&&(this.bannerLines.visible=!0),this.mats.banner.opacity=.07,this.mats.ring.uniforms.uHide.value=0,this.tourX=null,this.dim&&(this.dim.visible=this.arrows.visible=!0),this.introDone=!1,this.skipIntro()}ready(){this.invalidate()}labels(t){let e=this.plate.chips;Ft(this.scene,this.e,e);for(let i of e.items.keys())t&&i!=="leader"?e.show(i):e.hide(i);e.leadersOn=t,this.chipsOn=t,this.invalidate()}cast(){return this.skipIntro(),this.shell?(this.mats.shell.uniforms.uCast.value=0,this.scene.signed=!0,this.mats.ring.uniforms.uCol.value=this.ringColors(),this.edge&&this.edge.material.color.copy(this.tok.contract),this.tween(this.opts.reduced?0:900,t=>{this.mats.shell.uniforms.uCast.value=G(t)},"cast")):Promise.resolve()}release(){this.skipIntro();let t=this.ringList.findIndex(n=>(n.state===_.WIN||n.state===_.LOSS)&&!n.open&&n.side!==0&&n.state!==_.GHOST),e=t>=0?t:this.ringList.findIndex(n=>n.state===_.WIN||n.state===_.LOSS);if(e<0)return Promise.resolve();let i=this.ringList[e];i.side||(i.side=i.state===_.WIN?1:-1,this.ra.side.array[e]=i.side,this.ra.side.needsUpdate=!0);let s=this.opts.reduced?0:700;return this.tween(s,n=>{this.ra.open.array[e]=G(n),this.ra.open.needsUpdate=!0},"open").then(()=>this.tween(this.opts.reduced?0:400,n=>{this.mats.shell.uniforms.uTint.value=n,this.mats.shell.uniforms.uTintCol.value=i.state===_.WIN?this.tok.win:this.tok.loss},"tint"))}highlight(t){this.highlighted.seq=t;let e=(this.scene.history||[]).find(n=>n.seq===t),i=e&&e.counted?e.look_number:null;this.setRingHighlight(i);let s=this.plate.chips;if(e&&e.z!==null&&e.z!==void 0){let n=this.e.beads.find(a=>a.seq===t),o=`${e.look_number?"Look "+e.look_number:"Refresh "+e.seq+" (not a look)"} \xB7 ${Number(e.n).toLocaleString("en")} per arm \xB7 Flagsmith ${e.ctw}${e.needs?" \xB7 needs "+e.needs+" (z\xA0"+e.bz_text+")":""}`;s.set("leader",o,[n.x,n.y,0],{cls:"leader",align:n.y>0?"below":"above",dy:n.y>0?8:-8,prio:0})}else s.hide("leader");this.placeBeads(this.progress??this.threadSegs),this.invalidate()}setRingHighlight(t){this.highlighted.k=t;let e=this.ra.hi.array;this.ringList.forEach((i,s)=>{e[s]=t!==null&&i.k===t&&i.state!==_.GHOST?1:0}),this.ra.hi.needsUpdate=!0}highlightRing(t,e){this.setRingHighlight(t);let i=this.plate.chips;if(t!==null&&e){let s=this.ringList.find(n=>n.k===t&&n.state!==_.GHOST);i.set("leader",e,[s.x,s.r,0],{cls:"leader",align:"above",dy:-6,prio:0}),i.hide("first"),i.hide("last")}else i.hide("leader"),this.chipsOn&&(i.show("first"),i.show("last"));this.invalidate()}pick(t,e){let i=this.canvas.getBoundingClientRect(),s=t-i.left,n=e-i.top,o=null,a=10;for(let r of this.e.beads){if(r.kind==="tick")continue;let[c,l]=this.project([r.x,r.y,0]),d=Math.hypot(c-s,l-n);d<a&&(a=d,o={type:"bead",seq:r.seq})}if(o)return o;a=6;for(let r of this.ringList)if(!(r.state===_.GHOST||r.k<0))for(let c=0;c<36;c++){let l=c/36*Mt,[d,h]=this.project([r.x,r.r*Math.sin(l),r.r*Math.cos(l)]),f=Math.hypot(d-s,h-n);f<a&&(a=f,o={type:"ring",k:r.k})}return o}bindPointer(){let t=this.canvas,e=null,i=()=>!this.opts.phone&&innerWidth>=640&&this.scene.kind!=="example";i()&&(this.plate.fig.dataset.drag="true"),t.addEventListener("pointerdown",s=>{!i()||s.button!==0||(e={x:s.clientX,y:s.clientY,moved:!1},t.setPointerCapture(s.pointerId))}),t.addEventListener("pointermove",s=>{if(e){let o=s.clientX-e.x,a=s.clientY-e.y;Math.abs(o)+Math.abs(a)>3&&(e.moved=!0),e.x=s.clientX,e.y=s.clientY,this.orbitVel.az=-o*.006,this.orbitVel.el=a*.006,this.applyOrbit();return}let n=this.pick(s.clientX,s.clientY);t.style.cursor=n?"pointer":""}),t.addEventListener("pointerup",s=>{e&&!e.moved&&this.click(s),e&&e.moved&&(this.inertia=!0,this.invalidate()),e=null}),t.addEventListener("click",s=>{i()||this.click(s)}),t.addEventListener("dblclick",()=>{i()&&this.plate.setView("inspect")})}click(t){let e=this.pick(t.clientX,t.clientY);e&&(e.type==="bead"?this.plate.emit("pick",e.seq):this.plate.emit("pick-ring",e.k))}applyOrbit(){this.view.az=Math.max(-35*et,Math.min(35*et,this.view.az+this.orbitVel.az)),this.view.el=Math.max(0,Math.min(28*et,this.view.el+this.orbitVel.el)),this.fanU&&(this.fanU.uFan.value=1),this.placeCamera(),this.invalidate()}bindVisibility(){new IntersectionObserver(t=>{this.visible=t[0].isIntersecting,this.visible&&(this.maybeStart(),this.invalidate())},{threshold:.01}).observe(this.stage),document.addEventListener("visibilitychange",()=>{document.hidden||this.invalidate(!0)})}bindTheme(){matchMedia("(prefers-color-scheme: dark)").addEventListener("change",()=>this.retheme()),new MutationObserver(()=>this.retheme()).observe(document.documentElement,{attributes:!0,attributeFilter:["data-theme"]})}retheme(){let t=this.tok=Qt();this.world.background=t.sheet.clone(),this.mats.ink.color.copy(t.ink),this.mats.hollow.color.copy(t.ink),this.mats.banner.color.copy(t.flagsmith),this.mats.shadow.color.copy(t.ink),this.mats.ring.uniforms.uCol.value=this.ringColors(),this.mats.ring.uniforms.uHair.value=t.hairline,this.mats.ring.uniforms.uSheet.value=t.sheet;let e=this.mats.shell.uniforms;e.uOut.value=t.enamel,e.uIn.value=t["enamel-in"],e.uLine.value=t.contract,e.uGround.value=t["enamel-in"],this.edge&&this.edge.material.color.copy(this.pencil?t.graphite:t.contract),this.bannerLines&&this.bannerLines.material.color.copy(t.flagsmith);for(let i of[this.thread,this.needle,this.dim])i&&i.material.color.copy(t.ink);this.arrows&&this.arrows.material.color.copy(t.ink),this.nowLine&&this.nowLine.material.color.copy(t.amber),this.fanU&&(this.fanU.uInk.value=t.ink,this.fanU.uFlag.value=t.flagsmith,this.fanU.uCon.value=t.contract),this.points&&(this.points.material.uniforms.uSheet.value=t.sheet),this.invalidate()}onLost(t){t.preventDefault(),this.lost++,this.stage.dataset.ready="svg",this.canvas.style.visibility="hidden",dt(this.plate,"3D view paused: showing the flat drawing.")}onRestored(){this.lost>1||this.slow||(this.canvas.style.visibility="",this.stage.dataset.ready="gl",this.stage.querySelector(".plate-note")?.remove(),this.invalidate(!0))}invalidate(t=!1){this.slow||(this.dirty=!0,t&&(this.visible=!0),!this.running&&this.visible&&!document.hidden&&(this.running=!0,this.last=performance.now(),requestAnimationFrame(e=>this.frame(e))))}frame(t){if(this.slow){this.running=!1;return}let e=Math.min(.05,(t-this.last)/1e3);this.last=t;let i=!1,s=[];for(let n of this.tweens){let o=St((t-n.start)/n.ms);n.fn(o),o>=1?n.resolve():s.push(n)}if(this.tweens=s,s.length&&(i=!0),this.springing&&this.current){let a=this.current.y,r=-2*.72*14*this.needleV-14*14*(this.needleY-a);this.needleV+=r*e,this.needleY+=this.needleV*e,Math.abs(this.needleY-a)<1e-4&&Math.abs(this.needleV)<.001&&(this.needleY=a,this.springing=!1),this.placeBeads(this.progress??this.threadSegs),i=i||this.springing}if(this.inertia&&(this.orbitVel.az*=.88,this.orbitVel.el*=.88,Math.abs(this.orbitVel.az)+Math.abs(this.orbitVel.el)<1e-4?this.inertia=!1:(this.applyOrbit(),i=!0)),this.dirty||i){this.hollow&&this.hollowList.length&&this.placeBeads(this.progress??this.threadSegs);let n=performance.now();if(this.renderer.render(this.world,this.camera),this.stage.dataset.ready!=="gl"&&this.lost===0&&!this.slow&&(this.stage.dataset.ready="gl"),this.plate.chips.place(o=>this.project(o),this.w,this.h),this.dirty=!1,this.frames++,i&&this.frameTimes.length<30&&(this.frameTimes.push(t-(this.prevFrame||t)),this.frameTimes.length===30&&this.checkSpeed(),this.slow)){this.running=!1;return}this.prevFrame=t,this.debugEl&&this.debug(performance.now()-n)}(i||this.dirty)&&this.visible&&!document.hidden?requestAnimationFrame(n=>this.frame(n)):(this.running=!1,this.prevFrame=0)}checkSpeed(){if(this.frameTimes.slice(1).reduce((e,i)=>e+i,0)/(this.frameTimes.length-1)>24&&!this.opts.debug&&!this.opts.forceGL){this.slow=!0;for(let i of this.tweens)i.resolve();this.tweens=[],this.springing=!1,this.inertia=!1,this.orbitVel={az:0,el:0},this.dirty=!1,this.running=!1,zt(),this.plate.fig.dataset.flat="true",this.canvas.style.display="none",this.stage.dataset.ready="svg",dt(this.plate,"Showing the flat drawing: this device was drawing slowly."),this.plate.placeFlat?.();let e=this.plate.tour;e&&this.plate.svgDriver&&(e.setDriver(this.plate.svgDriver),e.playing&&e.play())}}makeDebug(){let t=document.createElement("pre");return t.style.cssText="position:absolute;left:8px;bottom:8px;z-index:4;margin:0;padding:4px 6px;font:11px/14px var(--f-mono);background:var(--sheet);border:1px solid var(--rule);color:var(--ink)",t.setAttribute("aria-hidden","true"),t.dataset.debug="1",this.stage.appendChild(t),window.__ulyssesInstrument=this,t}debug(t){let e=this.renderer.info.render;this.debugEl.textContent=`calls ${e.calls}  tris ${e.triangles}  frame ${t.toFixed(1)}ms  frames ${this.frames}  dpr ${this.dpr}`}};function Ae(u,t){let e=new kt(u,t);return{setView:i=>e.setView(i),highlight:i=>e.highlight(i),highlightRing:(i,s)=>e.highlightRing(i,s),cast:()=>e.cast(),release:()=>e.release(),tourDriver:{reset:()=>e.tourReset(),rings:(i,s)=>e.tourRings(i,s),banner:i=>e.tourBanner(i),drawTo:(i,s)=>e.tourDrawTo(i,s),finish:()=>e.tourFinish()},setFan:i=>{e.fanU&&("look"in i&&(e.fanU.uLook.value=i.look),"filter"in i&&(e.fanU.uFilter.value=i.filter),e.invalidate())},inst:e}}export{Ae as mountInstrument};
